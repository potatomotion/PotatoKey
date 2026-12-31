bl_info = {"name":"PotatoKey","author":"Potato Studio","version":(2,6,15),"blender":(5,3,0),"location":"Timeline > Header > PotatoKey","category":"Animation"}
import json, time, struct
from . import language, updates, workarea, graph_view
from pathlib import Path as _Path
_loaded_info=_Path(__file__).read_bytes().splitlines()[0]
from . import spatial
from . import path_keys
from functools import lru_cache
from copy import copy as shallow_copy
from bisect import bisect_left, bisect_right
from itertools import groupby
from types import SimpleNamespace
from mathutils import Vector
from threading import current_thread, main_thread
import bpy, gpu, blf, os, math, traceback, colorsys, contextlib
from gpu_extras.batch import batch_for_shader
from bpy.props import StringProperty, IntProperty, BoolProperty, FloatProperty, FloatVectorProperty, CollectionProperty

VIS=('hide_viewport','hide_render')
# On layers that keep their own visibility, and the two curve modifiers that hide them outside their strip.
OWN='_pm_own_visibility'
CLIPS=('PotatoKey in','PotatoKey out')
PROP={'T':'color','P':'location','R':'rotation_euler','S':'scale'}
NAMES={'location':'位置','rotation_euler':'旋转','scale':'缩放','rotation_quaternion':'四元数'}
clip=None
key_clipboard=()
values=None
runner=None
_view_cache={}  # Scene UID -> simple values only, never RNA references.
font=0

def transforms(o):
    rotation='rotation_'+o.rotation_mode.lower() if o.rotation_mode in ('QUATERNION','AXIS_ANGLE') else 'rotation_euler'
    return [('location','位置','XYZ'),(rotation,'旋转','WXYZ' if rotation=='rotation_quaternion' else 'AXYZ' if rotation=='rotation_axis_angle' else 'XYZ'),('scale','缩放','XYZ'),('color','不透明度','A')]

def props(o):
    extra=[('delta_location','增量位置','XYZ'),('delta_scale','增量缩放','XYZ')]
    if o.rotation_mode=='QUATERNION':extra.insert(1,('delta_rotation_quaternion','增量旋转','WXYZ'))
    elif o.rotation_mode!='AXIS_ANGLE':extra.insert(1,('delta_rotation_euler','增量旋转','XYZ'))
    return transforms(o)+extra

AXIS_INK={'X':'axis_x','Y':'axis_y','Z':'axis_z','W':'axis_w','A':'axis_w'}

def graph_ink(obj,fc,mode,axes):
    # AUTO_RGB may still be black until Blender has drawn its graph once.
    if fc.color_mode=='CUSTOM' or (fc.color_mode=='AUTO_RAINBOW' and any(fc.color)):
        return (*fc.color,1.)
    path=fc.data_path
    for prop,_,letters in props(obj):
        if path!=prop:continue
        if len(letters)==1 or (obj.name,path) not in axes:
            return 'combined_curve' if len(letters)>1 else 'curve'
        return AXIS_INK.get(letters[fc.array_index:fc.array_index+1],'curve')
    if path==spatial.PATH:return 'combined_curve'
    return 'curve' if mode==2 else ('axis_x','axis_y','axis_z','axis_w')[fc.array_index%4]

def factor(path,i,obj=None):
    if path==spatial.PATH and obj is not None:
        fs=spatial.mapping(obj)
        return 100/max(1,len(fs[0].keyframe_points)-1) if fs else 1
    if obj is not None and effects.owns(path.lstrip('~')):return effects.multiplier(obj,path)
    if path in ('color','scale','delta_scale'):return 100
    if path in ('rotation_euler','delta_rotation_euler') or (path=='rotation_axis_angle' and i==0):return 180/math.pi
    return 1

OPACITY_TYPES={'MESH','CURVE','FONT','SURFACE','META','CURVES'}

def has_opacity(o):
    return o.type in OPACITY_TYPES or comps.is_layer(o)

def layer_props(o,channels,full=False):
    active={c.data_path for c in channels}
    paths=set()
    if o.type=='LIGHT' and not full:
        rot=transforms(o)[1][0]
        paths={'POINT':{'location'}, 'SUN':{rot}, 'SPOT':{'location',rot},
               'AREA':{'location',rot,'scale'}}.get(o.data.type,set())
    for k,(path,label,axes) in enumerate(props(o)):
        if path=='color' and not has_opacity(o):continue
        if paths and path.removeprefix('delta_') not in paths and path not in active:continue
        yield k,path,label,axes

def panel_order(item):
    # Presentation order only. Keep RNA indices and Action channels untouched.
    path=item[1]
    base=path.removeprefix('delta_')
    return (path!=base,0 if base=='location' else 1 if base=='scale' else 3 if base=='color' else 2)

def solid_driver(mat,o):
    ad=mat.animation_data
    return ad and any(fc.data_path=='diffuse_color' and fc.array_index==3 and
        any(v.name=='pm_alpha' and v.targets[0].id==o for v in fc.driver.variables)
        for fc in ad.drivers)

def opacity(o):
    if comps.is_layer(o):return comps.opacity(o)
    if o.type not in OPACITY_TYPES:raise ValueError('不透明度仅支持可着色物体和预合成')
    if not o.material_slots and (o.data.users>1 or o.data.library):raise ValueError('无材质的共享数据请先独立化')
    pending=[]
    for slot in o.material_slots:
        mat=slot.material
        if mat and mat.node_tree and mat.node_tree.nodes.get('PM · Alpha') and solid_driver(mat,o):continue
        if mat and (not mat.node_tree or not any(n.type=='OUTPUT_MATERIAL' and n.is_active_output and n.inputs['Surface'].is_linked for n in mat.node_tree.nodes)):
            raise ValueError('需要已连接表面的节点材质')
        pending.append((slot,mat))
    if not o.material_slots:pending.append((None,None))
    for slot,old in pending:
        mat=old.copy() if old else bpy.data.materials.new('PM · '+o.name)
        mat.use_nodes=True
        # A new opacity material must not share animation with the original.
        for part in (mat,mat.node_tree):
            ad=part.animation_data
            if ad and ad.action and (ad.action.library or action_slot_shared(part)):
                handle=ad.action_slot_handle
                ad.action=ad.action.copy()
                ad.action_slot_handle=handle
        tree=mat.node_tree
        if not tree.nodes.get('PM · Alpha'):
            out=next(n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output)
            socket=out.inputs['Surface']
            original=socket.links[0].from_socket
            mix=tree.nodes.new('ShaderNodeMixShader')
            mix.name='PM · Alpha'
            info=tree.nodes.new('ShaderNodeObjectInfo')
            transparent=tree.nodes.new('ShaderNodeBsdfTransparent')
            mix.location=out.location.copy()
            info.location=(mix.location.x-240,mix.location.y+480)
            transparent.location=(mix.location.x-240,mix.location.y+180)
            out.location.x+=240
            for src,dst in [(info.outputs['Alpha'],mix.inputs[0]),(transparent.outputs[0],mix.inputs[1]),(original,mix.inputs[2]),(mix.outputs[0],socket)]:tree.links.new(src,dst)
        # Solid / Material shading reads the viewport color, not the shader.
        mat.driver_remove('diffuse_color',3)
        drv=mat.driver_add('diffuse_color',3).driver
        drv.type='AVERAGE'
        var=drv.variables.new()
        var.name='pm_alpha'
        var.type='SINGLE_PROP'
        var.targets[0].id=o
        var.targets[0].data_path='color[3]'
        if slot is None:o.data.materials.append(mat)
        else:
            slot.link='OBJECT'
            slot.material=mat
    o.show_transparent=True

def symbol(keys,k):
    p=keys[k]
    if p.interpolation=='CONSTANT':return 'hold'
    if p.handle_left_type==p.handle_right_type=='AUTO' and (
            p.interpolation=='BEZIER' or k and keys[k-1].interpolation=='BEZIER'):
        return 'round'
    incoming=k>0 and keys[k-1].interpolation=='BEZIER'
    outgoing=k+1<len(keys) and p.interpolation=='BEZIER'
    # Blender's default AUTO_CLAMPED keys do ease: smooth in passing, a full
    # stop at the ends and turns. A plain diamond must only ever mean linear.
    if incoming and outgoing and p.handle_left_type==p.handle_right_type=='AUTO_CLAMPED':
        return 'ease' if abs(p.handle_right.y-p.co.y)<=1e-6*max(1.,abs(p.co.y)) else 'round'
    auto_in=incoming and p.handle_left_type=='AUTO'
    auto_out=outgoing and p.handle_right_type=='AUTO'
    if incoming and outgoing and continuous(p) or auto_in and auto_out:return 'round'
    if auto_in and not outgoing:return 'round_in'
    if auto_out and not incoming:return 'round_out'
    left=incoming and p.handle_left_type in ('FREE','ALIGNED','AUTO_CLAMPED')
    right=outgoing and p.handle_right_type in ('FREE','ALIGNED','AUTO_CLAMPED')
    if (left and right) or (left and k==len(keys)-1) or (right and not k):return 'ease'
    return 'in' if left else 'out' if right else 'normal'

def still(keys,k):
    # An axis that does not move around this key says nothing about its easing.
    return all(keys[j].co.y==keys[k].co.y for j in (k-1,k+1) if 0<=j<len(keys))

def curves(o):
    ad=getattr(o,'animation_data',None)
    if ad and ad.action and ad.action_slot:
        for l in ad.action.layers:
            for s in l.strips:
                bag=s.channelbag(ad.action_slot)
                if bag: yield from bag.fcurves

def action_slot_shared(owner):
    ad=getattr(owner,'animation_data',None)
    if not ad or not ad.action:return False
    act=ad.action
    if act.users-int(act.use_fake_user)<=1:return False
    slot=getattr(ad,'action_slot',None)
    if not slot:return True
    try:
        users=slot.users()
        return len(users)>1 or (len(users)==1 and users[0]!=owner)
    except Exception:return True

def guard(o,moving=False):
    """moving: everything on the layer shifts by the same amount, which drivers and shared actions survive."""
    ad=o.animation_data
    if o.pm_lock:raise ValueError('图层已锁定')
    if o.library or not o.is_editable:raise ValueError('链接图层不可编辑')
    if ad:
        if ad.nla_tracks:raise ValueError('图层使用了 NLA 轨道')
        if ad.action and ad.action.library:raise ValueError('链接动作不可编辑')
        if not moving and action_slot_shared(o):raise ValueError('多个对象共用同一动画槽，请先独立化')
        if not moving and any(not fx.tag(c) and not spatial.owned(c) for c in ad.drivers):raise ValueError('图层使用了外部驱动')
    for c in curves(o):check_curve(c,moving)

def clips(fc):return [m for m in fc.modifiers if m.type=='LIMITS' and m.name in CLIPS]
def extras(fc):return [m for m in fc.modifiers if m.type!='LIMITS' or m.name not in CLIPS]

def check_curve(fc,moving=False):
    if fc.lock or (fc.group and fc.group.lock):raise ValueError('动画曲线或通道组已锁定')
    # A plain cycle hangs on the keys and moves with them.
    if any(not moving or m.type!='CYCLES' or m.use_restricted_range for m in extras(fc)):raise ValueError('动画曲线带有修改器')
    if fc.sampled_points:raise ValueError('请先把采样曲线转换为关键帧')


def span(o,s):
    return (o.pm_in,o.pm_out) if o.pm_span else workarea.comp(s)

def driven(o,path=None):
    """Its visibility follows something else."""
    ad=o.animation_data
    return bool(ad) and any((c.data_path==path if path else c.data_path in VIS) and not fx.tag(c) and not spatial.owned(c) for c in ad.drivers)

def made(o,c):
    """A constant track that only carries the ends of the strip."""
    return c.data_path in o.get(OWN,'').split() and len(c.keyframe_points)<2

def own_visibility(o):
    """Hidden by the user, or shown and hidden by an animation of the user's."""
    tracks={c.data_path:c for c in curves(o) if c.data_path in VIS}
    return driven(o) or any(not made(o,c) for c in tracks.values()) or any(
        getattr(o,p) for p in VIS if p not in tracks and not (p=='hide_render' and o.get(matte.HIDDEN,{}).get('render')))

def blinks(o):
    """Time alone can hide it in the viewport."""
    return o.pm_span or driven(o,'hide_viewport') or any(c.data_path=='hide_viewport' for c in curves(o))

def vis_tracks(o):
    ad=o.animation_data
    if not (ad and ad.action and ad.action_slot):return []
    return [(bag,c) for layer in ad.action.layers for strip in layer.strips
            if (bag:=strip.channelbag(ad.action_slot)) for c in bag.fcurves if c.data_path in VIS]

def setclip(o,a,b):
    """A strip for a layer that keeps its own visibility: outside of it the layer is hidden, inside nothing changes."""
    if not -1048573<=a<=b<=1048573: raise ValueError('出入点无效')
    own=o.get(OWN,'').split()
    ad=o.animation_data
    users=ad.action_slot.users() if ad and ad.action and ad.action_slot else ()
    for path in VIS:
        if driven(o,path):continue
        tracks=[c for c in curves(o) if c.data_path==path]
        if not tracks:
            # Hidden all the time, so there is nothing to limit.
            if any(getattr(u,path,False) for u in {o,*users}):continue
            o.keyframe_insert(path,frame=a)
            tracks=[next(c for c in curves(o) if c.data_path==path)]
            tracks[0].keyframe_points[0].interpolation='CONSTANT'
            own.append(path)
        for c in tracks:
            for m in clips(c):c.modifiers.remove(m)
            for name,first,last in zip(CLIPS,(-1048574,b+1),(a-1/256,1048574)):
                m=c.modifiers.new('LIMITS')
                m.name=name
                m.min_y=1
                m.use_min_y=m.use_restricted_range=True
                m.frame_start=first
                m.frame_end=last
                m.show_expanded=False
            c.update()
    o[OWN]=' '.join(dict.fromkeys(own))
    o.pm_span=True
    o.pm_in=a
    o.pm_out=b
    o.update_tag()

def unclip(o):
    for bag,c in vis_tracks(o):
        path=c.data_path
        if made(o,c):
            bag.fcurves.remove(c)
            setattr(o,path,False)
        else:
            for m in clips(c):c.modifiers.remove(m)
            c.update()
    del o[OWN]
    o.update_tag()

def check_span(o,s):
    if OWN in o:
        if own_visibility(o):raise ValueError('已存在自定义可见性动画')
        return
    for c in curves(o):
        if c.data_path in VIS:
            a,b=span(o,s)
            if not o.pm_span or [(p.co.x,p.co.y) for p in c.keyframe_points]!=[(a-1,1),(a,0),(b+1,1)]:
                raise ValueError('已存在自定义可见性动画')
    if not o.pm_span and (o.hide_viewport or (o.hide_render and not o.get(matte.HIDDEN,{}).get('render'))):
        raise ValueError('请先取消隐藏')

def setspan(o,a,b):
    if not -1048573<=a<=b<=1048573: raise ValueError('出入点无效')
    if OWN in o:
        if own_visibility(o):return setclip(o,a,b)
        unclip(o)
    for c in curves(o):
        if c.data_path in VIS: c.keyframe_points.clear()
    for path in VIS:
        fc=next((c for c in curves(o) if c.data_path==path),None)
        if not fc:
            o.keyframe_insert(path,frame=a)
            fc=next(c for c in curves(o) if c.data_path==path)
            fc.keyframe_points.clear()
        for t,v in [(a-1,1),(a,0),(b+1,1)]:
            fc.keyframe_points.insert(t,v).interpolation='CONSTANT'
        fc.update()
        o.update_tag()
    o.pm_span=True
    o.pm_in=a
    o.pm_out=b
    matte.sync_span(o)

def reset_spans(scene,names,force=False):
    # Validate the whole batch first. Only remove the two visibility tracks
    # generated by setspan unless force=True (explicit user override).
    jobs=[]
    for name in dict.fromkeys(names):
        obj=scene.objects.get(name)
        if not obj or not obj.is_editable:raise ValueError('图层已变更或不可编辑')
        if not obj.pm_span:continue
        guard(obj)
        if OWN in obj:
            jobs.append((obj,None))
            continue
        if not force:check_span(obj,scene)
        if matte.HIDDEN in obj:raise ValueError('请先恢复遮罩层可见性')
        tracks=vis_tracks(obj)
        if not force and (len(tracks)!=2 or {c.data_path for _,c in tracks}!=set(VIS) or any(
                c.mute or (c.group and (c.group.lock or c.group.mute)) or
                any(k.interpolation!='CONSTANT' for k in c.keyframe_points)
                for _,c in tracks)):
            raise ValueError('已存在自定义可见性动画，可在「时间 → 强制清除出入点」中重置')
        jobs.append((obj,tracks))
    for obj,tracks in jobs:
        if tracks is None:unclip(obj)
        else:
            for bag,c in tracks:bag.fcurves.remove(c)
            obj.hide_render=obj.hide_viewport=False
        obj.pm_span=False
        if motion.SOURCE in obj:del obj[motion.SOURCE]
        obj.update_tag()
    if jobs:refresh(scene)
    return bool(jobs)

def shift(c,keys,d):
    dest=[p.co.x+(d if i in keys else 0) for i,p in enumerate(c.keyframe_points)]
    if any(y-x<.01 for x,y in zip(dest,dest[1:])): raise ValueError('不能跨越相邻关键帧')
    for i in keys:
        p=c.keyframe_points[i]
        p.co_ui.x=p.co.x+d
    c.update()

def copyshape(p,q):
    dx,dy=q.co-p.co
    if p.interpolation=='LINEAR':return 'LINEAR',0,0,0,0
    if p.interpolation!='BEZIER' or abs(dy)<1e-7:raise ValueError('请选择不同值的贝塞尔段或线性段')
    return 'BEZIER',(p.handle_right.x-p.co.x)/dx,(p.handle_right.y-p.co.y)/dy,(q.co.x-q.handle_left.x)/dx,(q.co.y-q.handle_left.y)/dy

def batch_targets(ctx,src,key,grouped):
    # The active channel identifies the property. Other selected objects
    # can supply valid segments even if that channel has only one key.
    check_channel(src)
    targets=[]
    for obj in ctx.selected_objects:
        guard(obj)
        for fc in animated(obj):
            if fc.data_path==src.data_path and (grouped or fc.array_index==src.array_index) and len(fc.keyframe_points)>key+1:
                targets.append(fc)
    if not targets:raise ValueError('选区没有匹配的动画段')
    return targets

def shape(p,q,data):
    mode,a,b,c,d=data
    dx,dy=q.co-p.co
    p.interpolation=mode
    if mode=='BEZIER':
        p.handle_right_type=q.handle_left_type='FREE'
        p.handle_right=(p.co.x+dx*a,p.co.y+dy*b)
        q.handle_left=(q.co.x-dx*c,q.co.y-dy*d)

# Whole-vector easing commands: every axis of an unsplit property changes together.
GROUPED_EASE=('ease','linear','hold','paste','reverse','late_peak','bounce','elastic')

def motion_preset(p,q,op):
    if op=='late_peak':
        duration=q.co.x-p.co.x
        p.interpolation='BEZIER'
        p.handle_right_type=q.handle_left_type='FREE'
        p.handle_right=(p.co.x+.93*duration,p.co.y)
        q.handle_left=(q.co.x-.27*duration,p.co.y)
    else:
        p.interpolation=op.upper()
        p.easing='EASE_OUT'

def object_curves(o):
    return [c for c in curves(o) if c.data_path not in VIS and len(c.keyframe_points)]

class RelatedCurve:
    # The same RNA path can occur in many shader trees on the same object.
    # Qualify only the panel identity. Never write this token into Blender.
    __slots__=('curve','owner','category','source','shared','data_path')
    def __init__(self,fc,owner,category,source,shared):
        self.curve=fc
        self.owner=owner
        self.category=category
        self.source=source
        self.shared=shared
        self.data_path=f'@{owner.session_uid}:{fc.data_path}'

    def __getattr__(self,name):
        return getattr(self.curve,name)

def related_curves(o,include_empty=False):
    seen=set()
    def visit(owner,category,source,shared=False):
        if owner is None or owner.session_uid in seen:return
        seen.add(owner.session_uid)
        shared=shared or bool(owner.library) or owner.users-int(owner.use_fake_user)>1
        for fc in curves(owner):
            if include_empty or len(fc.keyframe_points):
                yield RelatedCurve(fc,owner,category,source,shared)
        tree=getattr(owner,'node_tree',None)
        if tree:yield from visit(tree,category,source,shared)
        if isinstance(owner,bpy.types.NodeTree):
            for node in owner.nodes:
                if node.type=='GROUP' and node.node_tree:
                    yield from visit(node.node_tree,category,source+' / '+node.node_tree.name,shared)
    for slot in o.material_slots:
        mat=slot.material
        if mat:yield from visit(mat,'材质',mat.name,slot.link=='DATA' and o.data.users>1)
    for mod in o.modifiers:
        group=getattr(mod,'node_group',None)
        if group:yield from visit(group,'几何节点',mod.name)
        tex=getattr(mod,'texture',None)
        if tex:yield from visit(tex,'纹理',tex.name)
    data=o.data
    if data:
        category={'LIGHT':'灯光','CAMERA':'摄像机','CURVE':'曲线','FONT':'文字','ARMATURE':'骨架'}.get(o.type,'对象数据')
        yield from visit(data,category,data.name)
        keys=getattr(data,'shape_keys',None)
        if keys:yield from visit(keys,'形态键',keys.name,data.users>1)
    for system in o.particle_systems:
        yield from visit(system.settings,'粒子',system.name)

def animated(o):
    channels=[]
    for fc in curves(o):
        if fc.data_path==spatial.BACKUP:continue
        if not len(fc.keyframe_points) or fc.data_path in VIS and made(o,fc):continue
        if fc.data_path in VIS and o.pm_span and len(fc.keyframe_points)==3:
            # Hide only our own layer trim keys, not user visibility animation.
            if [(p.co.x,p.co.y) for p in fc.keyframe_points]==[(o.pm_in-1,1),(o.pm_in,0),(o.pm_out+1,1)]:continue
        channels.append(fc)
    channels.extend(related_curves(o))
    return channels

def has_animated_rows(obj,full_lights):
    return bool(animated(obj))

def check_channel(fc):
    if not isinstance(fc,RelatedCurve):return
    ad=fc.owner.animation_data
    action=fc.id_data
    if not fc.owner.is_editable or fc.owner.library:raise ValueError('链接数据不可编辑')
    if action.library:raise ValueError('链接动作不可编辑')
    if fc.shared:raise ValueError('多个对象共用此数据，请先独立化')
    if action_slot_shared(fc.owner):raise ValueError('多个对象共用同一动画槽，请先独立化')
    if ad.nla_tracks:raise ValueError('数据使用了 NLA 轨道')
    check_curve(fc)


def channel_category(fc):
    if fc.data_path==spatial.PATH:return '空间路径',''
    if isinstance(fc,RelatedCurve):return fc.category,fc.source
    path=fc.data_path
    if effects.owns(path):return effects.CATEGORY,''
    if path.startswith('constraints['):return '约束',''
    if path.startswith('pose.'):return '骨骼',''
    if path.startswith('['):return '自定义属性',''
    if path.startswith('particle_systems['):return '粒子',''
    if path.startswith(('hide_','visible_')):return '可见性',''
    return '对象属性',''

PARAM_NAMES={'Quaternion Rotation':'四元数旋转','Euler Rotation':'欧拉旋转','Axis-Angle Rotation':'轴角旋转',
    'Delta Rotation (Quaternion)':'增量四元数旋转','Delta Rotation (Euler)':'增量欧拉旋转',
    'Diffuse Roughness':'漫反射粗糙度','Metallic':'金属度','Roughness':'粗糙度','Base Color':'基础色','Alpha':'透明度',
    'Emission Color':'自发光颜色','Emission Strength':'自发光强度','Color':'颜色','Strength':'强度',
    'Factor':'系数','Value':'数值','Scale':'缩放','Rotation':'旋转','Location':'位置',
    'Power':'功率','Energy':'能量','Focal Length':'焦距','Width':'宽度','Amount':'数量',
    'Influence':'影响','Count':'数量','Thickness':'厚度','Size':'尺寸','Offset':'偏移',
    'Levels':'级别','Diffuse Color':'漫射颜色','Viewport Color':'视口颜色','Distance':'距离',
    'Disable in Viewports':'视口禁用','Disable in Renders':'渲染禁用','Show in Viewport':'视口显示'}

def describe_channel(obj,fc):
    if fc.data_path==spatial.PATH:return '位置进度',''
    if effects.owns(fc.data_path):
        try:return effects.describe(obj,fc.data_path,fc.array_index)
        except (ValueError,AttributeError,TypeError):pass
    owner=fc.owner if isinstance(fc,RelatedCurve) else obj
    path=fc.curve.data_path if isinstance(fc,RelatedCurve) else fc.data_path
    head,_,tail=path.rpartition('.')
    label=tail.replace('_',' ').title()
    detail=''
    try:
        parent=owner.path_resolve(head) if head else owner
        if tail=='default_value' and hasattr(parent,'node'):
            node=parent.node
            label=parent.name or node.label or node.name
            detail=node.label or node.name
            if node.type=='BSDF_PRINCIPLED' and detail=='Principled BSDF':detail='原理化 BSDF'
        elif path.endswith('"]') and '["' in path:
            prefix,_,custom=path.rpartition('["')
            label=custom[:-2]
            if prefix:
                part=owner.path_resolve(prefix)
                detail=getattr(part,'name','')
                group=getattr(part,'node_group',None)
                if group:
                    label=next((v.name for v in group.interface.items_tree if getattr(v,'identifier',None)==label),label)
        else:
            prop=parent.bl_rna.properties.get(tail)
            if prop:label=prop.name or label
            if head:detail=getattr(parent,'name','')
        label={'rotation_quaternion':'四元数旋转','rotation_euler':'欧拉旋转','rotation_axis_angle':'轴角旋转',
               'delta_rotation_quaternion':'增量四元数旋转','delta_rotation_euler':'增量欧拉旋转'}.get(tail,label)
        raw=owner.path_resolve(path)
        if not isinstance(raw,str) and hasattr(raw,'__len__'):
            axis=fc.array_index
            names='RGBA' if 'color' in (path+label).lower() else 'WXYZ' if 'quaternion' in path else 'XYZW'
            label=PARAM_NAMES.get(label,label)+' '+(names[axis] if axis<len(names) else str(axis+1))
        if path.startswith('key_blocks[') and detail:label,detail=detail,''
    except (TypeError,ValueError,AttributeError,KeyError,IndexError):
        pass
    return PARAM_NAMES.get(label,label),detail

def additional_groups(obj,channels):
    standard={path for path,_,_ in props(obj)}
    groups={}
    for ci,fc in enumerate(channels):
        path=fc.data_path
        if path in standard and (path!='color' or (has_opacity(obj) and fc.array_index==3)):continue
        category,source=channel_category(fc)
        if category==effects.CATEGORY and text_ui.owns(obj,path):category=text_ui.CATEGORY
        groups.setdefault(category,{}).setdefault(source,[]).append((ci,fc))
    return groups

def apply_ease(keys,indices,op):
    for j in indices:
        point=keys[j]
        if j and op!='fout':
            prev=keys[j-1]
            # The far end of a linear segment stays linear, whatever handle it hides.
            if prev.interpolation=='LINEAR' and j-1 not in indices:prev.handle_right_type='VECTOR'
            prev.interpolation='BEZIER'
            point.handle_left_type='FREE'
            point.handle_left=(point.co.x-(point.co.x-prev.co.x)/3,point.co.y)
        if j+1<len(keys) and op!='fin':
            if point.interpolation=='LINEAR' and j+1 not in indices:keys[j+1].handle_left_type='VECTOR'
            point.interpolation='BEZIER'
            point.handle_right_type='FREE'
            point.handle_right=(point.co.x+(keys[j+1].co.x-point.co.x)/3,point.co.y)

def point_interpolation(keys,j,auto):
    # Blender stores interpolation on the segment's first key. Preserve
    # the far tangent when only one end of the segment becomes linear.
    p=keys[j]
    kind='AUTO' if auto else 'VECTOR'
    if j:
        prev=keys[j-1]
        if prev.interpolation=='LINEAR' and auto:
            prev.handle_right_type='VECTOR'
            prev.interpolation='BEZIER'
        elif prev.interpolation=='BEZIER' and not auto and prev.handle_right_type in ('VECTOR','AUTO_CLAMPED'):
            prev.interpolation='LINEAR'
    if auto:
        if j+1<len(keys) and p.interpolation!='BEZIER':
            keys[j+1].handle_left_type='VECTOR'
        p.interpolation='BEZIER'
    elif (j+1==len(keys) or p.interpolation!='BEZIER' or
          keys[j+1].handle_left_type in ('VECTOR','AUTO_CLAMPED')):
        p.interpolation='LINEAR'
    p.handle_left_type=p.handle_right_type=kind

def selected_edit(scene,selection,mode,delta):
    groups={}
    for name,path,axis,t in selection:
        groups.setdefault((name,path,axis),set()).add(t)
    if not groups:raise ValueError('请先选择关键帧')
    tasks=[]
    for (name,path,axis),times in groups.items():
        ob=scene.objects.get(name)
        if not ob:raise ValueError('图层已变更，请重新框选')
        guard(ob)
        curves_=[fc for fc in animated(ob) if fc.data_path==path and fc.array_index==axis]
        if len(curves_)!=1:raise ValueError('通道已变更，请重新框选')
        fc=curves_[0]
        check_channel(fc)
        indices={j for j,p in enumerate(fc.keyframe_points) if p.co.x in times}
        if len(indices)!=len(times):raise ValueError('关键帧已变更，请重新框选')
        if mode=='shift':
            dest=[p.co.x+(delta if j in indices else 0) for j,p in enumerate(fc.keyframe_points)]
            if any(b-a<.01 for a,b in zip(dest,dest[1:])):raise ValueError('不能跨越相邻关键帧')
        tasks.append((ob,fc,indices))
    for ob,fc,indices in tasks:
        if mode=='delete' and fc.data_path==spatial.PATH and path_keys.remove(ob,fc,indices):continue
        if mode=='delete':
            # All channels were validated before the first edit. RNA point
            # references become invalid on removal, so look them up by index.
            points=fc.keyframe_points
            fits=strays_at(fc)
            if len(points)==len(indices):points.clear()
            else:
                for j in sorted(indices,reverse=True):points.remove(points[j],fast=True)
            fc.update()
            settle_at(fc,fits)
            fc.id_data.update_tag()
        elif mode=='shift':shift(fc,indices,delta)
        elif mode in ('point_auto','point_linear'):
            for j in sorted(indices):point_interpolation(fc.keyframe_points,j,mode=='point_auto')
            fc.update()
            fc.id_data.update_tag()
        else:
            apply_ease(fc.keyframe_points,sorted(indices),mode)
            fc.update()

def refresh(s):
    for obj in s.objects:
        if obj.animation_data and obj.animation_data.drivers:fx.sync_samples(obj)
    s.frame_set(s.frame_current,subframe=s.frame_subframe)
    if s==bpy.context.scene:spatial.sync_camera_gizmo(bpy.context.view_layer.objects.active)

HANDLES={'out','in','speedout','speedin'}

def snap_step(e):
    """Shift snaps a handle every 5 degrees or percent."""
    return 5 if e.shift else 0

def snap_grip(tx,ty,direction,reach,step,previous=None):
    """Turn a grip offset in pixels to the nearest angle. Returns the offset and its angle."""
    out=max(0.,tx*direction)
    raw=math.degrees(math.atan2(ty,out))
    angle=previous if previous is not None and abs(previous-raw)<=step*.63 else step*round(raw/step)
    c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
    if abs(angle)==90:c=0.
    length=max(0.,out*c+ty*s)
    if c*length>reach:length=reach/c
    return direction*c*length,s*length,angle

def value_grip(dx,dy,direction,inverse=False):
    # Extend very short tangents along their true direction so the grip
    # remains accessible. Above 38 UI pixels the mapping is exactly 1:1.
    length=math.hypot(dx,dy)
    if length>=38:return dx,dy
    if length<1e-9:return (0.,0.) if inverse else (17.*direction,0.)
    target=max(.001,(length-17)*38/21) if inverse else 17+length*21/38
    return dx*target/length,dy*target/length

RULER_HEIGHT=44

def time_label(frame,rate,full=False):
    # Nominal, non-drop timecode, including fractional-rate projects.
    sign='-' if frame<0 else ''
    seconds,sub=divmod(abs(frame),rate)
    minutes,sec=divmod(seconds,60)
    hours,minute=divmod(minutes,60)
    if full:return f'{sign}{hours:02}:{minute:02}:{sec:02}:{sub:02}'
    if sub:return f'{sign}{sub:02}f'
    if hours:return f'{sign}{hours}:{minute:02}:{sec:02}:00f'
    if minutes:return f'{sign}{minute:02}:{sec:02}:00f'
    return f'{sign}{sec:02}:00f'

def visible_keys(keys,start,end,segments=False):
    # F-Curves are sorted in time. Include the segment crossing either
    # edge of the viewport, without walking thousands of offscreen keys.
    n=len(keys)
    if n<24:return range(n-int(segments))
    lo,hi=0,n
    while lo<hi:
        mid=(lo+hi)//2
        if keys[mid].co.x<start:lo=mid+1
        else:hi=mid
    first=max(0,lo-int(segments))
    hi=n
    while lo<hi:
        mid=(lo+hi)//2
        if keys[mid].co.x<=end:lo=mid+1
        else:hi=mid
    return range(first,min(lo,n-int(segments)))

def time_ticks(start,span,width,rate,frames=False):
    # Subdivide whole frames or whole seconds. Never draw ticks at fractional frames.
    px=width/span
    if frames:
        choices=[n*10**k for k in range(7) for n in (1,2,5)]
        major=next(n for n in choices if n*px>=48)
        step=next(n for n in choices if major%n==0 and n*px>=8)
        for frame in range(math.ceil(start/step)*step,math.floor((start+span)/step)*step+1,step):
            yield frame,(f'{frame}f' if frame%major==0 else '')
        return
    choices=[n for n in range(1,rate+1) if rate%n==0]
    choices.extend(rate*n*10**k for k in range(7) for n in (2,5,10))
    major=next(n for n in choices if n*px>=(44 if n<rate else 68))
    step=next(n for n in choices if major%n==0 and n*px>=8)
    for frame in range(math.ceil(start/step)*step,math.floor((start+span)/step)*step+1,step):
        label=time_label(frame,rate) if frame%major==0 else ''
        yield frame,label

def speed_ruler(span):
    # Preserve the pick gap between a key and its shortest handle.
    minimum=max(6.,min(15.,span*.2))
    travel=max(1.,(span*.5-min(5.,span*.075)-minimum)/.999)
    return minimum-.001*travel,travel

def quadratic_roots(a,b,c):
    if abs(a)<1e-15:
        return () if abs(b)<1e-15 else (-c/b,)
    det=b*b-4*a*c
    if det<0:return ()
    d=math.sqrt(det)
    return ((-b-d)/(2*a),(-b+d)/(2*a))

def bezier_samples(p,q,fps,speed,width,height):
    # Evaluate in the cubic parameter, not at uniform time intervals.
    # This retains detail where the time tangent becomes nearly vertical.
    a,b,c,d=tuple(p.co),tuple(p.handle_right),tuple(q.handle_left),tuple(q.co)
    # Sample at the upper edge of a resolution band. The screen-space
    # error bound still holds when zooming out within that band. Vertical
    # speed tangents use a width-dependent secant and need the exact width.
    margin=(d[0]-a[0])*1.e-8
    if not speed or a[0]+margin<b[0]<=c[0]<d[0]-margin:
        width=1<<(max(128,math.ceil(width))-1).bit_length()
    return cubic_samples(a,b,c,d,fps,speed,width,height)

# Pure numeric inputs only. A handle edit, zoom or change of FPS cannot
# reuse stale samples, and undo cannot leave invalid RNA references here.
@lru_cache(maxsize=1536)
def cubic_samples(start,outgoing,incoming,end,fps,speed,width,height):
    x0,y0=start
    x1,y1=outgoing
    x2,y2=incoming
    x3,y3=end
    span=x3-x0
    a,b,c=x1-x0,x2-x1,x3-x2
    d,e,f=y1-y0,y2-y1,y3-y2
    ax,bx,cx=a-2*b+c,2*(b-a),a
    ay,by,cy=d-2*e+f,2*(e-d),d
    def sample(u):
        v=1-u
        x=x0+u*(3*cx+u*(1.5*bx+u*ax))
        if not speed:return x,y0+u*(3*cy+u*(1.5*by+u*ay))
        dx=v*v*a+2*v*u*b+u*u*c
        dy=v*v*d+2*v*u*e+u*u*f
        if dx<=span*1.e-10 and abs(dy)<1.e-12:
            dx,dy=abs(2*ax*u+bx),abs(2*ay*u+by)
            if dx<1.e-12 and dy<1.e-12:dx,dy=abs(ax),abs(ay)
        if dx<=span*1.e-10:
            # Existing outside curves can have a true vertical tangent.
            # Use the secant over a resolvable interval for its display only.
            h=.5/max(1.,width)**(1/3)
            l,r=max(0.,u-h),min(1.,u+h)
            mean=(l+r)*.5
            sq=(l*l+l*r+r*r)/3.
            dx,dy=cx+bx*mean+ax*sq,cy+by*mean+ay*sq
        return x,abs(dy)*fps/max(dx,span*1.e-10)
    count=max(12,min(96,math.ceil(width/10)))
    params={i/count for i in range(count+1)}
    roots=quadratic_roots(ay,by,cy)
    if speed:
        # Zeros of (dy/dx)' are the true speed extrema.
        roots+=quadratic_roots(ay*bx-by*ax,2*(ay*cx-cy*ax),by*cx-cy*bx)
    params.update(u for u in roots if 0<u<1)
    knots=[(u,*sample(u)) for u in sorted(params)]
    low=min(row[2] for row in knots) if not speed else 0.
    high=max(row[2] for row in knots)
    sx=width/span
    sy=height/max(high-low,1.e-6)
    ts=[x0]
    vs=[knots[0][2]]
    def refine(u,x,y,v,z,w,depth):
        t=(u+v)*.5
        mx,my=sample(t)
        dx,dy=(z-x)*sx,(w-y)*sy
        # Bound the midpoint's perpendicular distance in screen pixels.
        if depth<11 and abs(dx*(my-y)*sy-dy*(mx-x)*sx)>.18*math.hypot(dx,dy):
            refine(u,x,y,t,mx,my,depth+1)
            refine(t,mx,my,v,z,w,depth+1)
        else:
            ts.append(z)
            vs.append(w)
    for first,last in zip(knots,knots[1:]):refine(*first,*last,0)
    ts[-1]=x3
    return ts,vs

def graph_samples(fc,p,q,fps,speed,width,height):
    start,end=p.co.x,q.co.x
    if (p.interpolation=='BEZIER' and not fc.modifiers and
            start<=p.handle_right.x<=end and start<=q.handle_left.x<=end):
        return bezier_samples(p,q,fps,speed,width,height)
    if not fc.modifiers and p.interpolation=='CONSTANT':
        if speed:return (start,end),(0.,0.)
        return (start,end,end),(p.co.y,p.co.y,q.co.y)
    count=max(8,min(1024,round(width*.6)))
    times=[start+(end-start)*k/count for k in range(count+1)]
    vals=[fc.evaluate(t) for t in times]
    if speed:
        rates=[abs(b-a)*fps*count/(end-start) for a,b in zip(vals,vals[1:])]
        vals=[rates[0]]+[(a+b)*.5 for a,b in zip(rates,rates[1:])]+[rates[-1]]
    return times,vals

def scalar_interval(fc,keys,j,p,q,fps,speed,width,height,gain):
    """Only numeric data, independent of clipping, selection and view origin."""
    times,vals=graph_samples(fc,p,q,fps,speed,width,height)
    if gain!=1:vals=[v*gain for v in vals]
    link=None
    handles=[]
    if p.interpolation=='BEZIER':
        if speed and j and keys[j-1].interpolation=='BEZIER':
            if continuous(p):link='ALIGNED'
            elif cornered(p):link='CORNER'
        if speed:
            span=q.co.x-p.co.x
            travel=abs(q.co.y-p.co.y)
        for u,h,kind in ((p,p.handle_right,p.handle_right_type),(q,q.handle_left,q.handle_left_type)):
            influence=speed_influence(span,travel,h.x-u.co.x,h.y-u.co.y) if speed else None
            handles.append((h.x,h.y*gain,influence,kind))
    return times,vals,link,handles


def visible_values(ts,vs,X,L,R):
    """Bounds at both edges plus the interior samples, without projecting a whole path."""
    # Compare in the same coordinates as visible_coords. At high zoom a
    # subframe just outside the time range can round onto the last pixel.
    a=bisect_left(ts,L,key=X)
    b=bisect_right(ts,R,key=X)
    values=vs[a:b]
    for i,edge in ((a,L),(b,R)):
        if 0<i<len(ts):
            x=X(ts[i-1])
            z=X(ts[i])
            if x<edge<z:
                v=vs[i-1]+(vs[i]-vs[i-1])*(edge-x)/(z-x)
                values=(*values,v)
    return values

def visible_coords(ts,vs,X,Y,left,right,*,simplify=True):
    coords=[]
    prev=None
    for t,v in zip(ts,vs):
        x,y=X(t),Y(v)
        if prev:
            a,b=prev
            if a<left<x:coords.append((left,b+(y-b)*(left-a)/(x-a)))
            if a<right<x:coords.append((right,b+(y-b)*(right-a)/(x-a)))
        if left<=x<=right:
            if not simplify or not coords or math.hypot(coords[-1][0]-x,coords[-1][1]-y)>.01:coords.append((x,y))
        if x>right:break
        prev=x,y
    return coords


def clipped_lines(coords,bottom,top):
    # During a drag the scale is fixed. Clip excursions outside the plot.
    part=[]
    for (x,y),(u,v) in zip(coords,coords[1:]):
        if min(y,v)>top or max(y,v)<bottom:continue
        if not part:
            if y<bottom or y>top:
                edge=max(bottom,min(top,y))
                part.append((x+(u-x)*(edge-y)/(v-y),edge))
            else:part.append((x,y))
        if v<bottom or v>top:
            edge=max(bottom,min(top,v))
            part.append((x+(u-x)*(edge-y)/(v-y),edge))
            yield part
            part=[]
        else:part.append((u,v))
    if len(part)>1:yield part

@lru_cache(maxsize=1536)
def graph_columns(ts,vs,left,length,L,R):
    """Horizontal coordinates and bounds survive every step of a vertical fit."""
    xs=[L+(t-left)*(R-L)/length for t in ts]
    # Keep the original edge interpolation and 0.01 px distance test where
    # clipping or nearly vertical samples depend on the current Y transform.
    if len(xs)<2 or xs[0]<L or xs[-1]>R or any(b-a<=.01 for a,b in zip(xs,xs[1:])):return None
    high=max(vs)
    return tuple(zip(xs,vs)),min(vs),high,xs[vs.index(high)]

def strip_columns(ts,vs,left,length,L,R):
    columns=graph_columns(ts,vs,left,length,L,R)
    if columns:return columns
    def X(t):return L+(t-left)*(R-L)/length
    pairs=visible_coords(ts,vs,X,float,L,R,simplify=False)
    if len(pairs)<2:return
    # A speed extremum often coincides with a subdivision knot to within
    # float noise. Drop it only if the 0.01 px test holds at every GPU scale.
    clean=[]
    tolerance=(max(v for _,v in pairs)-min(v for _,v in pairs))*1e-8
    for x,v in pairs:
        if clean and x-clean[-1][0]<=.01:
            if abs(x-clean[-1][0])<.005 and abs(v-clean[-1][1])<=tolerance:continue
            return
        clean.append((x,v))
    if len(clean)<2:return
    x,high=max(clean,key=lambda p:p[1])
    return clean,min(v for _,v in clean),high,x

def graph_projector(transform):
    # Hit tests may run after paint. Capture numeric graph bounds only.
    g_left,g_length,L,R,lo,rise,bottom,top=transform
    pitch=(R-L)/g_length
    def X(t):return L+(t-g_left)*pitch
    def Y(v):return 58+(v-lo)*rise
    def column_x(t):return L+(t-g_left)*(R-L)/g_length
    def project_line(ts,vs):
        columns=graph_columns(tuple(ts),tuple(vs),g_left,g_length,L,R) if len(ts)<=128 else None
        if columns:
            pairs,small,large,x=columns
            y0,y1=Y(small),Y(large)
            peak=x,y1
            if y0>top-1 or y1<bottom+1:return peak,()
            coords=[(x,58+(v-lo)*rise) for x,v in pairs]
            if y0>=bottom+1 and y1<=top-1:return peak,(coords,)
            return peak,clipped_lines(coords,bottom+1,top-1)
        coords=visible_coords(ts,vs,column_x if len(ts)<=128 else X,Y,L,R)
        if len(coords)<2:return None,()
        return max(coords,key=lambda p:p[1]),clipped_lines(coords,bottom+1,top-1)
    return project_line

@contextlib.contextmanager
def plot_viewport(bottom,top,unit,edges=None):
    """Clip transformed background strokes without changing Blender's scissor state."""
    old=gpu.state.viewport_get()
    x,y,w,h=old
    base=round((bottom+1)*unit)
    size=max(1,round((top-1)*unit)-base)
    # Rebase clip coordinates so that every point stays at its original pixel.
    with gpu.matrix.push_pop_projection():
        matrix=gpu.matrix.get_projection_matrix()
        matrix[1]=matrix[1]*(h/size)+matrix[3]*((h-2*base-size)/size)
        offset,width=0,w
        if edges:
            offset=edges[0]
            width=max(1,edges[1]-offset)
            matrix[0]=matrix[0]*(w/width)+matrix[3]*((w-2*offset-width)/width)
        gpu.matrix.load_projection_matrix(matrix)
        try:
            gpu.state.viewport_set(x+offset,y+base,width,size)
            yield width,size
        finally:gpu.state.viewport_set(*old)

def speed_influence(span,travel,dt,dv):
    # Time and value extents both limit a tangent. Invert the same mapping
    # used during editing so the onscreen handle tracks the pointer.
    return min(1.,max(abs(dt)/span,abs(dv)/travel if travel else 0.))

def drag_rate(initial,delta,span,travel):
    # Short slow intervals may join a much faster one. Limit the actual
    # handle coordinates in speed_tangent, not the speed/average ratio.
    if not travel:return 0.
    rate=initial+delta
    return max(0.,rate) if math.isfinite(rate) else initial

def continuous(k):
    return k.handle_left_type==k.handle_right_type=='ALIGNED'

def joinable(keys,j):
    return (0<j<len(keys)-1 and keys[j-1].interpolation in ('BEZIER','LINEAR')
            and keys[j].interpolation in ('BEZIER','LINEAR'))

def tangent_rate(k,incoming):
    h=k.handle_left if incoming else k.handle_right
    return (h.y-k.co.y)/(h.x-k.co.x) if h.x!=k.co.x else 0.

def tangent_influence(keys,j,incoming):
    k=keys[j]
    h=k.handle_left if incoming else k.handle_right
    other=keys[j-1 if incoming else j+1]
    return speed_influence(abs(other.co.x-k.co.x),abs(other.co.y-k.co.y),
                           h.x-k.co.x,h.y-k.co.y)

def pair_tangents(keys,j,source_in,other_influence,through=False):
    # The shared slope is native Blender state, so it follows the key
    # through retiming, undo and saving. Each side retains its own influence.
    k=keys[j]
    slope=tangent_rate(k,source_in)
    far=keys[j+1 if source_in else j-1]
    span=abs(far.co.x-k.co.x)
    distance=abs(far.co.y-k.co.y)
    through=through and level(far.co.y,k.co.y)
    if slope and not distance and not through:
        # The far side stands still, so this key rests, whatever rounding left behind.
        slope=0.
        side='handle_left' if source_in else 'handle_right'
        setattr(k,side+'_type','FREE')
        setattr(k,side,(getattr(k,side).x,k.co.y))
    reach=min(span,distance/abs(slope)) if slope and not through else span
    length=max(.001,min(other_influence,1.))*reach
    sign=1 if source_in else -1
    x=struct.unpack('f',struct.pack('f',k.co.x+sign*length))[0]
    if x==k.co.x:
        # Too steep for a frame's float precision. Use the shortest handle there is.
        x=struct.unpack('f',struct.pack('f',k.co.x+sign*max(1.e-6,abs(k.co.x)*2**-22)))[0]
    partner=(x,k.co.y+slope*(x-k.co.x))
    if source_in:k.handle_right=partner
    else:k.handle_left=partner
    k.handle_left_type=k.handle_right_type='ALIGNED'

def join_targets(tracks,path,axis,frame):
    for fc in tracks:
        if fc.data_path!=path or axis>=0 and fc.array_index!=axis:continue
        keys=fc.keyframe_points
        j=next((i for i,k in enumerate(keys) if k.co.x==frame),-1)
        if joinable(keys,j):yield fc,j

def level(a,b):
    return abs(a-b)<=1e-6*max(1.,abs(a),abs(b))

def held(keys,j):
    """A continuous key next to a hold has no speed to give: the hold would start to move."""
    return (joinable(keys,j) and continuous(keys[j]) and
            any(level(keys[j].co.y,keys[i].co.y) for i in (j-1,j+1)))

def turns(keys,j):
    """The value goes back where it came from. A shared slope would carry it past the key first."""
    return joinable(keys,j) and (keys[j].co.y-keys[j-1].co.y)*(keys[j+1].co.y-keys[j].co.y)<0

def pinned(keys,j):
    return held(keys,j) or continuous(keys[j]) and turns(keys,j)

def stray(keys,j,incoming):
    """How far a tangent is off its interval: 0 fits, 1 too long, 2 wrong way or out of a hold."""
    seg=j-int(incoming)
    if not 0<=seg<len(keys)-1 or keys[seg].interpolation!='BEZIER':return 0
    k=keys[j]
    if (k.handle_left_type if incoming else k.handle_right_type) not in ('FREE','ALIGNED'):return 0
    y=k.co.y
    rise=keys[j-1 if incoming else j+1].co.y-y
    reach=(k.handle_left if incoming else k.handle_right).y-y
    slack=1e-6*max(1.,abs(y),abs(y+rise))
    if abs(reach)<=slack:return 0
    if abs(rise)<=slack or reach*rise<0:return 2
    return int(abs(reach)>abs(rise)+slack)

def strays(keys,indices=None):
    return {j:(stray(keys,j,True),stray(keys,j,False)) for j in (range(len(keys)) if indices is None else indices)}

def settle(keys,before):
    """Refit the tangents that a value change left pointing past or away from their neighbor.

    before is what strays() said earlier, so an overshoot drawn by hand is kept.
    A side marked 3 must not change at all, even if that breaks a shared slope.
    Returns the changed key indices."""
    changed=set()
    for j,old in before.items():
        if not 0<=j<len(keys):continue
        now=stray(keys,j,True),stray(keys,j,False)
        worse=[n>o for n,o in zip(now,old)]
        if not any(worse):continue
        k=keys[j]
        types=k.handle_left_type,k.handle_right_type
        joined=continuous(k)
        if joined and 3 in old:
            joined=False
            types='FREE','FREE'
        flat=joined and any(w and n==2 for w,n in zip(worse,now))
        for incoming,bad,kind in zip((True,False),worse,now):
            if not (bad or flat):continue
            side='handle_left' if incoming else 'handle_right'
            x,y=getattr(k,side)
            if flat or kind==2:y=k.co.y
            else:
                part=abs(keys[j-1 if incoming else j+1].co.y-k.co.y)/abs(y-k.co.y)
                x,y=k.co.x+(x-k.co.x)*part,k.co.y+(y-k.co.y)*part
            setattr(k,side+'_type','FREE')
            setattr(k,side,(x,y))
        k.handle_left_type,k.handle_right_type=types
        changed.add(j)
    return changed

def strays_at(fc):
    """The same report by time, for edits that add or remove keys."""
    keys=fc.keyframe_points
    return {keys[j].co.x:row for j,row in strays(keys).items()}

def settle_at(fc,before):
    """New keys count as fitting unless before says otherwise."""
    keys=fc.keyframe_points
    if settle(keys,{j:before.get(k.co.x,(0,0)) for j,k in enumerate(keys)}):fc.update()

# Bezier keys do not use their amplitude, and it follows them through retiming,
# copying, undo and saving. This value marks a key whose sides share one speed
# although their directions differ. Aligned handles can only share a direction.
CORNER=.8125
PLAIN_AMPLITUDE=.8

def cornered(k):
    return k.interpolation=='BEZIER' and k.amplitude==CORNER and k.handle_left_type==k.handle_right_type=='FREE'

def bound(members):
    """One speed on both sides. members are the (curve, index) of one property at one time."""
    keys=[fc.keyframe_points[j] for fc,j in members]
    if not keys or not all(continuous(k) or cornered(k) for k in keys):return False
    if not any(cornered(k) for k in keys):return True
    a,b=(math.hypot(*(tangent_rate(k,side) for k in keys)) for side in (True,False))
    return 0<max(a,b) and abs(a-b)<=2e-3*max(a,b)

class Joint:
    """Keeps the speed equal on both sides of a key where an axis turns back or stops.

    Such an axis cannot share its slope without running past the key. The other
    side gets the same speed instead, along its own way."""
    @classmethod
    def find(cls,tracks,frame,incoming):
        members=[]
        for fc in tracks:
            keys=fc.keyframe_points
            j=next((i for i,k in enumerate(keys) if k.co.x==frame),-1)
            if j<0:continue
            if not joinable(keys,j) or 'LINEAR' in (keys[j-1].interpolation,keys[j].interpolation):return None
            members.append((fc,j))
        if not bound(members):return None
        free=[(fc,j) for fc,j in members if cornered(fc.keyframe_points[j]) or pinned(fc.keyframe_points,j)]
        if not free:return None
        self=cls()
        self.incoming=incoming
        self.changed=False
        # Axes that pass straight through keep their slope, as long as another one can give the speed.
        self.members=free
        if not any(self.travels()):self.members=members
        if not any(self.travels()) or not any(self.travels(True)):return None
        for fc,_ in self.members:check_channel(fc)
        travels=self.travels()
        fc,j=self.members[travels.index(max(travels))]
        self.part=tangent_influence(fc.keyframe_points,j,not incoming)
        self.saved=[(fc,j,[(i,k.handle_left_type,k.handle_right_type,tuple(k.handle_left),tuple(k.handle_right),k.amplitude)
                           for i,k in enumerate(fc.keyframe_points) if abs(i-j)<=2]) for fc,j in self.members]
        return self

    def travels(self,near=False):
        step=1 if self.incoming!=near else -1
        result=[]
        for fc,j in self.members:
            a,b=fc.keyframe_points[j].co.y,fc.keyframe_points[j+step].co.y
            result.append(0. if level(a,b) else abs(a-b))
        return result

    def adopt(self,grip):
        if any((fc.data_path,fc.array_index)==(grip.fc.data_path,grip.fc.array_index) for fc,_ in self.members):
            grip.linked=grip.held=grip.pinned=grip.through=False
            grip.signed_rate=0.

    def follow(self):
        """Give the far side the speed that the near side has now."""
        self.changed=True
        rate=math.hypot(*(tangent_rate(fc.keyframe_points[j],self.incoming) for fc,j in self.members))
        travels=self.travels()
        total=math.hypot(*travels)
        for (fc,j),travel in zip(self.members,travels):
            keys=fc.keyframe_points
            k=keys[j]
            k.handle_left_type=k.handle_right_type='FREE'
            if rate:
                p,q=(k,keys[j+1]) if self.incoming else (keys[j-1],k)
                speed_tangent(p,q,self.incoming,self.part,rate*travel/total,protect_other_tangent(p,q,self.incoming))
                k.amplitude=CORNER
            else:
                k.handle_left,k.handle_right=(k.handle_left.x,k.co.y),(k.handle_right.x,k.co.y)
                k.handle_left_type=k.handle_right_type='ALIGNED'
                k.amplitude=PLAIN_AMPLITUDE
            update_graph_curve(fc,(j-1,j))

    def restore(self):
        if not self.changed:return
        self.changed=False
        for fc,j,rows in self.saved:
            keys=fc.keyframe_points
            for i,lt,rt,l,r,amplitude in rows:
                k=keys[i]
                k.handle_left_type,k.handle_right_type,k.amplitude=lt,rt,amplitude
                k.handle_left,k.handle_right=l,r
            fc.update()
            for i,_,_,l,r,_ in rows:
                k=fc.keyframe_points[i]
                if tuple(k.handle_left)!=l:k.handle_left=l
                if tuple(k.handle_right)!=r:k.handle_right=r

def set_continuous(fc,j,enable):
    keys=fc.keyframe_points
    if not joinable(keys,j):raise ValueError('请选择两侧都有贝塞尔或线性曲线的中间关键帧')
    k=keys[j]
    if k.amplitude==CORNER:k.amplitude=PLAIN_AMPLITUDE
    if enable:
        # Into a hold, or where the value turns back, the shared speed can
        # only be zero. Anything else runs past the key and returns.
        rests=turns(keys,j) or any(level(k.co.y,keys[i].co.y) for i in (j-1,j+1))
        # Converting a linear segment exposes two new handles. Restore the
        # original pair as well if the requested slope is unrepresentable.
        saved=[(i,keys[i].interpolation,keys[i].handle_right_type,tuple(keys[i].handle_right),
                keys[i+1].handle_left_type,tuple(keys[i+1].handle_left)) for i in (j-1,j)]
        try:
            for i in (j-1,j):
                if keys[i].interpolation=='LINEAR':
                    shape(keys[i],keys[i+1],('BEZIER',1/3,1/3,1/3,1/3))
            if rests:speed_tangent(keys[j-1],k,False,tangent_influence(keys,j,True),0.)
            pair_tangents(keys,j,True,tangent_influence(keys,j,False))
        except (ValueError,RuntimeError):
            for i,typ,rt,r,lt,l in saved:
                keys[i].interpolation=typ
                keys[i].handle_right_type=rt
                keys[i+1].handle_left_type=lt
                keys[i].handle_right=r
                keys[i+1].handle_left=l
            raise
    else:
        k.handle_left_type=k.handle_right_type='FREE'
    update_graph_curve(fc,(j-1,j))
    fc.id_data.update_tag()

def link_selection(scene,selection,enable,speed):
    """Validate all editable channels first. Roll back the entire operation on a failed joint."""
    wanted={}
    for name,path,axis,t in selection:
        wanted.setdefault(name,{}).setdefault((path,axis),set()).add(t)
    jobs=[]
    for name,rows in wanted.items():
        obj=scene.objects[name]
        guard(obj)
        for fc in animated(obj):
            times=rows.get((fc.data_path,fc.array_index))
            if not times:continue
            keys=fc.keyframe_points
            indices=[j for j,k in enumerate(keys) if k.co.x in times and joinable(keys,j)
                     and (continuous(k) or (speed or not enable) and cornered(k))!=enable]
            if indices:
                check_channel(fc)
                jobs.append((fc,indices,[key_data(k) for k in keys]))
    try:
        for fc,indices,_ in jobs:
            for j in indices:set_continuous(fc,j,enable)
    except Exception:
        for fc,_,original in jobs:
            for k,row in zip(fc.keyframe_points,original):write_key(k,row,row[0][0])
            fc.update()
            for k,(_,l,r,_) in zip(fc.keyframe_points,original):k.handle_left,k.handle_right=l,r
            fc.id_data.update_tag()
        raise
    return sum(len(indices) for _,indices,_ in jobs)

def speed_tangent(p,q,outgoing,influence,rate,opposite=None,direction=0.,over=0.):
    span=q.co.x-p.co.x
    travel=abs(q.co.y-p.co.y)
    sign=1 if q.co.y>=p.co.y else -1
    if not level(p.co.y,q.co.y):over=0.
    if over:
        # Both ends are at one value. A speed runs past it, that way, and comes back.
        sign=1 if over>0 else -1
        travel=direction=0.
    rate=max(0.,rate) if travel or over else 0.
    length=max(.001,min(1.,influence))*min(span,travel/rate if rate and not over else span)
    if opposite is not None:
        dt,dv=opposite
        length=min(length,1.99*span-dt)
        if rate and not over:length=min(length,(1.85*travel-dv)/rate)
    delta=length if outgoing else -length
    anchor=p if outgoing else q
    # Blender stores handles as floats. Derive the ordinate from the actual
    # stored time or short handles exhibit large jumps in dy/dx.
    hx=struct.unpack('f',struct.pack('f',anchor.co.x+delta))[0]
    if hx==anchor.co.x:
        step=max(1.e-6,abs(anchor.co.x)*2**-23)
        hx=struct.unpack('f',struct.pack('f',anchor.co.x+math.copysign(min(step,span),delta)))[0]
    # A speed is a magnitude. On a reversal an aligned handle can point
    # against its segment. Re-deriving its sign from the endpoints flips
    # BOTH tangents every time the user switches sides.
    reversed_slope=direction*sign<0.
    if reversed_slope:sign=-sign
    value=anchor.co.y+sign*(hx-anchor.co.x)*rate
    if not reversed_slope and not over:
        value=min(max(p.co.y,q.co.y),max(min(p.co.y,q.co.y),value))
    if outgoing:
        p.handle_right_type='FREE'
        p.handle_right=(hx,value)
    else:
        q.handle_left_type='FREE'
        q.handle_left=(hx,value)

def protect_other_tangent(p,q,outgoing):
    # Editing either end must also handle an out-of-range legacy tangent at
    # the other end. Leave unrelated intervals and valid tangents untouched.
    u,h=(q,q.handle_left) if outgoing else (p,p.handle_right)
    span=q.co.x-p.co.x
    travel=abs(q.co.y-p.co.y)
    dt=abs(h.x-u.co.x)
    dv=abs(h.y-u.co.y)
    if continuous(u) and p.co.x<=h.x<=q.co.x:
        # A valid aligned overshoot belongs to the adjacent key.
        return dt,min(dv,travel)
    if level(p.co.y,q.co.y):return min(dt,span),0.
    if not (p.co.x<=h.x<=q.co.x and min(p.co.y,q.co.y)<=h.y<=max(p.co.y,q.co.y)):
        rate=dv/dt if dt>1.e-7 else 0.
        speed_tangent(p,q,not outgoing,speed_influence(span,travel,dt,dv),rate)
        h=q.handle_left if outgoing else p.handle_right
        dt,dv=abs(h.x-u.co.x),abs(h.y-u.co.y)
    return dt,dv

def set_handle(p,q,op,x,y,direction=0.,over=0.):
    outgoing=op in ('out','speedout')
    anchor=p if outgoing else q
    p.interpolation='BEZIER'
    if op.startswith('speed'):
        influence=(x-p.co.x if outgoing else q.co.x-x)/(q.co.x-p.co.x)
        other=protect_other_tangent(p,q,outgoing)
        speed_tangent(p,q,outgoing,influence,y,other,direction,over)
        return
    else:x=min(q.co.x-.001,max(p.co.x+.001,x))
    if outgoing:
        p.handle_right_type='FREE'
        p.handle_right=(x,y)
    else:
        q.handle_left_type='FREE'
        q.handle_left=(x,y)

def update_graph_curve(fc,segments):
    # Blender can recalculate an AUTO/VECTOR/ALIGNED tangent at the other
    # end as a side effect of update(). Pin only handles that actually drift.
    keys=fc.keyframe_points
    expected=[]
    for j in {i for seg in segments for i in (seg,seg+1)}:
        for side,seg in (('handle_left',j-1),('handle_right',j)):
            if not 0<=seg<len(keys)-1 or keys[seg].interpolation!='BEZIER':continue
            if continuous(keys[j]):continue
            if getattr(keys[j],side+'_type')!='FREE':
                expected.append((j,side,tuple(getattr(keys[j],side))))
    fc.update()
    # Reacquire RNA after update. Pinning one side can make Blender
    # recompute its partner again, so recheck the remaining auto handles.
    while expected:
        keys=fc.keyframe_points
        stable=[]
        for j,side,coord in expected:
            actual=getattr(keys[j],side)
            if all(math.isclose(x,y,rel_tol=2e-7,abs_tol=1e-7) for x,y in zip(actual,coord)):
                stable.append((j,side,coord))
                continue
            setattr(keys[j],side+'_type','FREE')
            setattr(keys[j],side,coord)
        if len(stable)==len(expected):break
        expected=stable
        fc.update()


def speed_profile(data,seg,out):
    # Snapshot both sides before edits. Stretching only the handle time
    # would multiply the velocity by old_duration / new_duration.
    a,b=data[seg][0],data[seg+1][0]
    span,travel=b[0]-a[0],abs(b[1]-a[1])
    if data[seg][5]=='LINEAR':return 1/3,travel/span
    t,v=a if out else b
    hx,hy=data[seg][2] if out else data[seg+1][1]
    influence=speed_influence(span,travel,hx-t,hy-v)
    return influence,abs((hy-v)/(hx-t)) if abs(hx-t)>1e-6 else 0.

def way(d,scale):
    return 0 if abs(d)<=1e-6*max(1.,abs(scale)) else 1 if d>0 else -1

def lean(data,j,out):
    """Which way a tangent runs: 1 up, -1 down, 0 level."""
    co,left,right=data[j][:3]
    return way(right[1]-co[1] if out else co[1]-left[1],co[1])

def heading(data,j,out):
    """The way a speed on a level interval goes: on from the motion at the other side of its key."""
    near=j-1 if out else j+1
    y=data[j][0][1]
    beyond=0
    if 0<=near<len(data) and not level(data[near][0][1],y):
        beyond=way((y-data[near][0][1])*(1 if out else -1),y)
    return lean(data,j,out) or beyond or lean(data,j,not out)

def aligned_direction(data,j):
    co,left,right,lt,rt,_=data[j]
    if lt!='ALIGNED' or rt!='ALIGNED' or not 0<j<len(data)-1:return 0.
    return (right[1]-co[1] or co[1]-left[1] or co[1]-data[j-1][0][1]
            or data[j+1][0][1]-co[1])


SCALE_LINKS={'scale':'pm_scale_link','delta_scale':'pm_delta_scale_link'}

def can_split(path):
    return path!='color' and path not in SCALE_LINKS

def scale_linked(obj,path):
    return path in SCALE_LINKS and getattr(obj,SCALE_LINKS[path]) and not fx.blocked(obj,path,-1)

def scale_peers(obj,fc):
    """Axes whose curves are the same motion as fc while Scale is linked."""
    if not isinstance(fc,bpy.types.FCurve) or not scale_linked(obj,fc.data_path):return []
    a=fc.keyframe_points
    lead=max(range(len(a)),key=lambda j:abs(a[j].co.y),default=None)
    if lead is None or abs(a[lead].co.y)<1e-8:return []
    result=[]
    for other in animated(obj):
        b=other.keyframe_points
        if other.data_path!=fc.data_path or other.array_index==fc.array_index or len(a)!=len(b):continue
        ratio=b[lead].co.y/a[lead].co.y
        near=lambda p,q:abs(p[0]-q[0])<.001 and abs(p[1]*ratio-q[1])<.0001*max(1,abs(q[1]))
        if all(p.interpolation==q.interpolation and near(p.co,q.co) and near(p.handle_left,q.handle_left)
               and near(p.handle_right,q.handle_right) for p,q in zip(a,b)):
            check_channel(other)
            result.append((other,ratio))
    return result

def proportional_scale(base,axis,value):
    # Always use the original ratio, even after dragging through zero.
    pivot=base[axis]
    if abs(pivot)<1e-8:
        if all(abs(v)<1e-8 for v in base):return (value,)*3
        # A single zero axis has no usable ratio. Preserve the other axes.
        return tuple(value if j==axis else v for j,v in enumerate(base))
    result=tuple(value if j==axis else v*(value/pivot) for j,v in enumerate(base))
    if any(not math.isfinite(v) or abs(v)>3.4028234e38 for v in result):
        raise ValueError('缩放超出可用范围')
    return result

def vector_gaps(obj,path):
    """A legacy vector may have keys only on X. Never resample animated axes."""
    width=next((len(letters) for p,_,letters in props(obj) if p==path),0)
    if width<2:return (),()
    tracks=[fc for fc in animated(obj) if fc.data_path==path]
    if not tracks:return (),()
    missing=set(range(width))-{fc.array_index for fc in tracks}
    return sorted(missing),sorted({p.co.x for fc in tracks for p in fc.keyframe_points}) if missing else ()

def split_vector(obj,path):
    if not can_split(path):return
    missing,times=vector_gaps(obj,path)
    if not missing:return
    guard(obj)
    ad=obj.animation_data
    bags=[bag for layer in ad.action.layers for strip in layer.strips
          if (bag:=strip.channelbag(ad.action_slot)) and any(c.data_path==path for c in bag.fcurves)]
    if len(bags)!=1:raise ValueError('多个动画层使用此属性，无法安全分离')
    bag=bags[0]
    values=tuple(getattr(obj,path))
    old={c.array_index:c for c in bag.fcurves if c.data_path==path}
    created=[]
    filled=[]
    try:
        for axis in missing:
            fc=old.get(axis)
            if fc is None:
                fc=bag.fcurves.new(path,index=axis)
                created.append(fc)
            else:
                if fc.mute:raise ValueError('请先取消通道静音')
                filled.append(fc)
            points=fc.keyframe_points
            points.add(len(times))
            for k,t in zip(points,times):
                k.co=(t,values[axis])
                k.interpolation='BEZIER'
                k.handle_left_type=k.handle_right_type='AUTO_CLAMPED'
                k.select_control_point=k.select_left_handle=k.select_right_handle=False
            fc.update()
    except Exception:
        for fc in filled:fc.keyframe_points.clear()
        for fc in reversed(created):bag.fcurves.remove(fc)
        raise
    ad.action.update_tag()
    obj.update_tag()

def linked_keys(scene,selection,axes):
    """Expand existing component keys at each selected time, without baking."""
    result=set(selection)
    by_object={}
    for name,path,axis,t in selection:
        if path!='color' and (name,path) not in axes:
            by_object.setdefault(name,{}).setdefault(path,set()).add(t)
    for name,paths in by_object.items():
        obj=scene.objects.get(name)
        if obj is None:continue
        vectors={p for p,_,letters in props(obj) if len(letters)>1}
        for fc in animated(obj):
            path=fc.data_path
            if path in paths and path in vectors:
                result.update((name,path,fc.array_index,p.co.x) for p in fc.keyframe_points if p.co.x in paths[path])
    return result


# Copy plain values only. FCurve and Keyframe references expire on undo.
_KEY_FIELDS=('interpolation','easing','type','amplitude','back','period',
             'handle_left_type','handle_right_type','select_control_point',
             'select_left_handle','select_right_handle')

def key_data(k):
    return (tuple(k.co),tuple(k.handle_left),tuple(k.handle_right),
            tuple(getattr(k,field) for field in _KEY_FIELDS))

def write_key(k,data,frame):
    co,left,right,attrs=data
    dt=frame-co[0]
    k.co=(frame,co[1])
    for field,value in zip(_KEY_FIELDS,attrs):setattr(k,field,value)
    k.handle_left=(left[0]+dt,left[1])
    k.handle_right=(right[0]+dt,right[1])

def copy_keyframes(scene,selection):
    if not selection:raise ValueError('请先选择关键帧')
    groups={}
    for name,path,axis,t in selection:
        groups.setdefault(name,{}).setdefault((path,axis),set()).add(t)
    result=[]
    for name,channels in groups.items():
        obj=scene.objects.get(name)
        if not obj:raise ValueError('图层已变更，请重新选择')
        for fc in animated(obj):
            token=fc.data_path,fc.array_index
            if token not in channels:continue
            times=channels.pop(token)
            data=tuple(key_data(k) for k in fc.keyframe_points if k.co.x in times)
            if len(data)!=len(times):raise ValueError('关键帧已变更，请重新选择')
            result.append((obj.session_uid,*token,data))
        if channels:raise ValueError('通道已变更，请重新选择')
    return tuple(result)

def copy_layers(scene,names):
    # Folded rows and off-screen layers have no hit targets. Read their
    # actual animation, excluding the visibility keys used to trim strips.
    result=[]
    for name in dict.fromkeys(names):
        obj=scene.objects.get(name)
        if not obj:raise ValueError('图层已变更，请重新选择')
        for fc in animated(obj):
            data=tuple(key_data(k) for k in fc.keyframe_points)
            if data:result.append((obj.session_uid,fc.data_path,fc.array_index,data))
    if not result:raise ValueError('请先选择关键帧、有动画的属性或图层')
    return tuple(result)

def paste_keyframes(scene,clipboard,target='',replace=False,before_write=None):
    if not clipboard:raise ValueError('请先在 PotatoKey 中复制关键帧')
    # One origin for the entire clipboard, even if layers start at different times.
    if target and len({r[0] for r in clipboard})>1:
        raise ValueError('多图层关键帧需要分别粘贴回原图层')
    start=min(data[0][0][0] for *_,data in clipboard)
    delta=scene.frame_current+scene.frame_subframe-start
    objects={ob.session_uid:ob for ob in scene.objects}
    cache={}
    plans=[]
    destinations=set()
    pasted=set()
    # Resolve and validate every channel before writing any of them.
    for uid,path,axis,data in clipboard:
        obj=scene.objects.get(target) if target else objects.get(uid)
        if not obj:raise ValueError('找不到原图层，请重新复制')
        if obj.pm_lock or obj.library:raise ValueError(f'「{obj.name}」已锁定或来自链接库')
        if obj.name not in cache:
            cache[obj.name]=list(curves(obj))+list(related_curves(obj,include_empty=True))
        tracks=[c for c in cache[obj.name] if (c.data_path,c.array_index)==(path,axis)]
        if not tracks and target and path.startswith('@'):
            # A different layer may have a different material with the same socket.
            tracks=[c for c in cache[obj.name] if isinstance(c,RelatedCurve) and
                    c.curve.data_path==path.partition(':')[2] and c.array_index==axis]
        if len(tracks)!=1:raise ValueError('目标图层没有唯一匹配的动画通道')
        fc=tracks[0]
        check_channel(fc)
        owner=fc.owner if isinstance(fc,RelatedCurve) else obj
        raw_path=fc.curve.data_path if isinstance(fc,RelatedCurve) else path
        action=fc.id_data
        ad=owner.animation_data
        if (not owner.is_editable or action.library or action_slot_shared(owner) or
                ad.nla_tracks or fc.lock or fc.mute or extras(fc) or fc.sampled_points or
                (fc.group and (fc.group.lock or fc.group.mute)) or
                any(c.data_path==raw_path and c.array_index==axis for c in ad.drivers) or
                (raw_path in VIS and obj.pm_span and OWN not in obj)):
            raise ValueError('目标通道被锁定、共享或由其他动画控制')
        owner.path_resolve(raw_path)
        if fc.as_pointer() in destinations:raise ValueError('目标通道不唯一，请分别粘贴')
        destinations.add(fc.as_pointer())
        previous=tuple(key_data(k) for k in fc.keyframe_points)
        existing={row[0][0]:i for i,row in enumerate(previous)}
        entries=[]
        times=set()
        for row in data:
            t=struct.unpack('f',struct.pack('f',row[0][0]+delta))[0]
            if not -1048574<=t<=1048574:raise ValueError('目标超出可用时间范围')
            key=obj.name,fc.data_path,axis,t
            if key in pasted:raise ValueError('多个关键帧对应同一个目标位置')
            pasted.add(key)
            times.add(t)
            if t in existing and not replace:
                raise ValueError(f'「{obj.name}」第 {t:g} 帧已有关键帧，请移动播放头或选择「粘贴并替换同帧」')
            entries.append((existing.get(t),t,row))
        order=sorted(times.union(existing))
        if any(b-a<.0001 and (a in times or b in times) for a,b in zip(order,order[1:])):
            raise ValueError('目标关键帧间隔过小')
        plans.append((fc,owner,previous,entries))
    if before_write:before_write()
    changed=[]
    try:
        for fc,owner,previous,entries in plans:
            keys=fc.keyframe_points
            index=len(keys)
            added=sum(i is None for i,_,_ in entries)
            fits=strays_at(fc)
            if added:keys.add(added)
            changed.append((fc,owner,previous))
            for i,t,row in entries:
                if i is None:
                    i=index
                    index+=1
                write_key(keys[i],row,t)
            fc.update()
            # The copied motion stays as it was. Only the joints with the
            # surrounding keys are refitted.
            fresh={t for _,t,_ in entries}
            keys=fc.keyframe_points
            for j,k in enumerate(keys):
                if k.co.x in fresh:
                    fits[k.co.x]=tuple(3*(0<=i<len(keys) and keys[i].co.x in fresh) for i in (j-1,j+1))
            settle_at(fc,fits)
            fc.id_data.update_tag()
            owner.update_tag(refresh={'TIME'})
    except Exception:
        for fc,owner,previous in reversed(changed):
            keys=fc.keyframe_points
            keys.clear()
            if previous:keys.add(len(previous))
            for k,row in zip(keys,previous):write_key(k,row,row[0][0])
            fc.update()
            fc.id_data.update_tag()
            owner.update_tag(refresh={'TIME'})
        raise
    return pasted


def vector_property(obj,path,axes):
    return (obj.name,path) not in axes and any(p==path and len(a)>1 for p,_,a in props(obj))

@lru_cache(maxsize=512)
def vector_samples(start,end,parts):
    # Union of adaptive knots retains narrow extrema, including subframe peaks.
    # Sample each component on its own time basis. Never resample the Action.
    times={start,end}
    for ts,_ in parts:
        times.update(t for t in ts if start<t<end)
    times=sorted(times)
    def at(t,ts,vs):
        if t<=ts[0]:return vs[0]
        if t>=ts[-1]:return vs[-1]
        i=bisect_right(ts,t)
        u=(t-ts[i-1])/(ts[i]-ts[i-1])
        return vs[i-1]+(vs[i]-vs[i-1])*u
    return times,[math.hypot(*(at(t,*part) for part in parts)) for t in times]

def speed_intervals(group,left,right,fps,width,height):
    # Sweep union boundaries. An axis crossing a foreign key contributes
    # speed but never becomes an edit target at that frame.
    starts={}
    ends={}
    ids={}
    for name,ci,fc in group:
        keys=fc.keyframe_points
        for j in visible_keys(keys,left,right):
            t=keys[j].co.x
            if left<=t<=right:
                ids.setdefault(t,{})[name,fc.data_path,fc.array_index,t]=('key',name,ci,j,True)
        last=None
        for j in visible_keys(keys,left,right,segments=True):
            p,q=keys[j],keys[j+1]
            a,b=p.co.x,q.co.x
            if b<left or a>right or b<=a:continue
            ts,vs=graph_samples(fc,p,q,fps,True,(b-a)*width,height)
            if last is not None and continuous(p) and p.interpolation==keys[j-1].interpolation=='BEZIER':
                vs=[last,*vs[1:]]
            last=vs[-1]
            for index,t in ((j,a),(j+1,b)):
                ids.setdefault(t,{})[name,fc.data_path,fc.array_index,t]=('key',name,ci,index,True)
            starts.setdefault(a,{})[ci]=(j,tuple(ts),tuple(vs))
            ends.setdefault(b,[]).append(ci)
    live={}
    times=sorted(ids.keys()|starts.keys()|ends.keys())
    for a,b in zip(times,times[1:]):
        for ci in ends.get(a,()):live.pop(ci,None)
        live.update(starts.get(a,{}))
        if b<left or a>right:continue
        ts,vs=vector_samples(a,b,tuple((ts,vs) for _,ts,vs in live.values()))
        yield ts,vs,ids,live
    if len(times)==1:yield times,[0.],ids,{}

def speed_weights(values):
    # At rest use the segment direction. Otherwise preserve the velocity
    # ratios. A stationary component must never acquire motion.
    norm=math.hypot(*(v for v,d in values))
    travel=math.hypot(*(d for v,d in values))
    return [v/norm if norm else d/travel if travel else 0. for v,d in values]

def speed_delta(total,editable,delta):
    # Other axes may pass through this time with no key here.
    fixed=max(0.,total*total-editable*editable)
    return math.sqrt(max(0.,max(0.,total+delta)**2-fixed))-editable if delta else 0.

def split_motion_segment(fc,t):
    # Add a control exactly on the existing path, only on a vertical edit.
    # De Casteljau subdivision preserves both pieces and their endpoint slopes.
    keys=fc.keyframe_points
    i=bisect_right([k.co.x for k in keys],t)-1
    if not 0<=i<len(keys)-1:return False
    p,q=keys[i],keys[i+1]
    a,b,c,d=map(tuple,(p.co,p.handle_right,q.handle_left,q.co))
    if min(t-a[0],d[0]-t)<.01:return False
    linear=p.interpolation=='LINEAR'
    if not linear and p.interpolation!='BEZIER':return False
    def mix(l,r,u):
        return (l[0]+(r[0]-l[0])*u,l[1]+(r[1]-l[1])*u)
    if linear:
        b,c=mix(a,d,1/3),mix(a,d,2/3)
    if not a[0]<=b[0]<=d[0] or not a[0]<=c[0]<=d[0]:return False
    if a[1]==b[1]==c[1]==d[1]:return False
    low,high=0.,1.
    for _ in range(40):
        u=(low+high)*.5
        ab,bc,cd=mix(a,b,u),mix(b,c,u),mix(c,d,u)
        l,r=mix(ab,bc,u),mix(bc,cd,u)
        center=mix(l,r,u)
        if center[0]<t:low=u
        else:high=u
    before=[key_data(k) for k in keys]
    keys.insert(t,center[1],options={'FAST'})
    if len(keys)!=len(before)+1:raise ValueError('此处已有相邻关键帧')
    for j,row in enumerate(before):
        write_key(keys[j+(j>i)],row,row[0][0])
    p,k,q=keys[i],keys[i+1],keys[i+2]
    p.interpolation=k.interpolation='BEZIER'
    p.handle_right_type=q.handle_left_type='FREE'
    p.handle_right=ab
    q.handle_left=cd
    k.handle_left_type=k.handle_right_type='ALIGNED'
    k.handle_left=l
    k.handle_right=r
    update_graph_curve(fc,(i,i+1))
    return True

GRAPH_LIMIT=100  # Properties drawn at once for whole layers.

class SpeedDrag:
    """Merged points can sit on a moving component with no key of its own."""
    def __init__(self,view,scene,meta,y,x):
        self.scene=scene
        self.meta=meta
        self.mouse=y,x
        self.base=KeyDrag(view,scene,meta,y,x)
        self.selection=self.base.selection
        self.owners=self.base.owners
        self.properties=self.base.properties
        self.moving=self.base.moving.copy()
        self.origin=self.base.origin
        self.range=self.base.range
        self.last=self.base.last
        self.extra=[]
        self.vertical=None
        self.params=SimpleNamespace(**{k:getattr(view,k) for k in
            ('mode','axes','axis','value_axes','group_rates','L','R','H','length','left','low','scale')})
        self.params.marked=self.selection
        self.params.speed_picks=getattr(view,'speed_picks',{})
        self.params.gains=getattr(view,'gains',{})
        self.missing=[]
        for name,path,t in sorted({(n,p,t) for n,p,a,t in self.selection}):
            if (name,path,t) not in view.group_rates:continue
            for fc in animated(scene.objects[name]):
                if fc.data_path!=path or (name,path,fc.array_index,t) in self.selection:continue
                keys=fc.keyframe_points
                if keys[0].co.x<t<keys[-1].co.x:
                    check_channel(fc)
                    self.missing.append((fc,t))
                    self.moving.add(fc.as_pointer())

    @property
    def changed(self):
        return bool(self.extra) or self.base.changed or bool(self.vertical and self.vertical.changed)

    def prepare(self):
        self.base.restore()
        self.base.last=(0,0.)
        for fc,t in self.missing:
            self.extra.append((fc,t,[key_data(k) for k in fc.keyframe_points]))
            if not split_motion_segment(fc,t):self.extra.pop()
        self.params.crossing={(fc.as_pointer(),t) for fc,t,_ in self.extra}
        self.vertical=KeyDrag(self.params,self.scene,self.meta,*self.mouse,origin=self.origin)

    def move(self,dt,dy):
        # Keep horizontal retiming free of inserted points, including after
        # changing direction or returning to the starting height.
        if abs(dy)<2 and not getattr(self,'precise',False):dy=0.
        switched=False
        if dy and self.missing and self.vertical is None:
            self.prepare()
            switched=True
        elif not dy and self.vertical:
            self.restore()
            switched=True
        gesture=self.vertical or self.base
        selected=gesture.move(dt,dy)
        self.last=gesture.last
        if switched and selected is None:return gesture.selection.copy()
        return selected

    def restore(self):
        if self.vertical:
            self.vertical.restore()
            self.vertical=None
        for fc,t,rows in reversed(self.extra):
            keys=fc.keyframe_points
            if len(keys)==len(rows)+1:
                k=next(k for k in keys if k.co.x==t)
                keys.remove(k,fast=True)
            for k,row in zip(keys,rows):write_key(k,row,row[0][0])
            fc.update()
            for k,(_,l,r,_) in zip(fc.keyframe_points,rows):
                k.handle_left=l
                k.handle_right=r
            fc.id_data.update_tag()
        self.extra.clear()
        self.base.restore()
        self.base.last=(0,0.)

class GraphMotion:
    """Accumulate logical-pixel deltas so precision can change mid-drag."""
    def __init__(self,x,y,grab=False):
        self.x,self.y=x,y
        self.dx=self.dy=0.
        self.axis=None
        self.grab=grab
        self.precise=False

    def update(self,e,x,y,fine=None):
        if e.type in ('X','Y') and e.value=='PRESS' and not e.is_repeat:
            self.axis=None if self.axis==e.type else e.type
        if fine is None:fine=e.shift
        rate=.1 if fine else 1.
        if fine and (x!=self.x or y!=self.y):self.precise=True
        self.dx+=(x-self.x)*rate
        self.dy+=(y-self.y)*rate
        self.x,self.y=x,y
        return (0. if self.axis=='Y' else self.dx,0. if self.axis=='X' else self.dy)


class PointSnap:
    """Shift on a dragged graph point. It stops at its own height and frame, at the other
    points, at the lines of the ruler, at the playhead and at markers."""
    REACH=8.
    on=False
    def __init__(self,view,scene,meta,origin,mouse_y):
        self.last_frame=self.last_row=None
        own=[p[1] for p in view.dots if p[3]==meta]
        self.y=min(own,key=lambda y:abs(y-mouse_y),default=mouse_y)
        rest=[p for p in view.dots if not p[2]&view.marked]
        self.rows=[self.y,*own,*(p[1] for p in rest),*view.ticks]
        self.origin=origin
        self.frames=[origin,scene.frame_current,*(k.frame for k in scene.timeline_markers),*(k[3] for p in rest for k in p[2])]

    def __call__(self,dx,dy,ratio):
        """Pixels in. Returns whole frames, pixels, and the frame and the height that hold the point."""
        want=self.origin+dx*ratio
        frame=self.last_frame=graph_view.latch(want,self.frames,self.last_frame,self.REACH*ratio,2*ratio)
        row=self.last_row=graph_view.latch(self.y+dy,self.rows,self.last_row,self.REACH)
        return (round(dx*ratio) if frame is None else round(frame-self.origin),
                dy if row is None else row-self.y,frame,row)

class KeyDrag:
    """One immutable baseline for time, value and endpoint speed edits."""
    def __init__(self,view,scene,meta,mouse_y,mouse_x=None,origin=None):
        self.mode=view.mode
        self.last=(0,0.)
        self.changed=False
        self.selection=view.marked.copy()
        self.value_axes=getattr(view,'value_axes',{})
        self.axes=getattr(view,'axes',())
        self.range=(view.low,view.low+(view.H-RULER_HEIGHT-84)/view.scale) if self.mode else None
        self.unit=1/view.scale if self.mode else 0.
        self.gains=getattr(view,'gains',{}) if self.mode else {}
        self.fps=scene.render.fps/scene.render.fps_base
        scans={}
        def scan(obj):
            if obj.session_uid not in scans:scans[obj.session_uid]=animated(obj)
            return scans[obj.session_uid]
        track=scan(scene.objects[meta[1]])[meta[2]]
        self.origin=origin if origin is not None else track.keyframe_points[meta[3]].co.x
        meta_path,meta_axis=track.data_path,track.array_index
        picks=getattr(view,'speed_picks',{})
        self.min_dt,self.max_dt=-2097148,2097148
        self.tasks=[]
        self.neighbours={}
        self.loose=set()
        self.fits={}
        self.vector_weights={}
        self.over={}        # Which way a level interval goes when its speed is pulled up
        self.crossing=getattr(view,'crossing',set())
        self.vector_rates=getattr(view,'group_rates',{}) if self.mode==2 else {}
        expanded=linked_keys(scene,self.selection,self.axes)
        if self.vector_rates:self.selection=expanded
        groups={}
        for name,path,axis,t in expanded:
            groups.setdefault((name,path,axis),set()).add(t)
        self.properties={k[:2] for k in groups}
        self.owners={name for name,_ in self.properties}
        self.moving=set()
        # A combined marker cannot cross a neighboring marker on another axis.
        for name,path in self.properties:
            obj=scene.objects.get(name)
            if not obj or not vector_property(obj,path,self.axes):continue
            selected={t for n,p,_,t in self.selection if (n,p)==(name,path)}
            times=sorted({p.co.x for c in scan(obj) if c.data_path==path for p in c.keyframe_points})
            for a,b in zip(times,times[1:]):
                if a in selected and b not in selected:self.max_dt=min(self.max_dt,max(0,math.floor(b-a-.01)))
                if b in selected and a not in selected:self.min_dt=max(self.min_dt,min(0,math.ceil(a-b+.01)))
        self.joints=[]
        joined=set()
        for name,path in self.properties if self.mode==2 else ():
            obj=scene.objects.get(name)
            if not obj:continue
            tracks=[c for c in scan(obj) if c.data_path==path]
            for bundle in [tracks] if vector_property(obj,path,self.axes) else [[c] for c in tracks]:
                for t in {k[3] for c in bundle for k in self.selection if k[:3]==(name,path,c.array_index)}:
                    joint=Joint.find(bundle,t,True) or Joint.find(bundle,t,False)
                    if not joint:continue
                    self.joints.append(joint)
                    joined.update((name,path,c.array_index,t) for c in bundle)
        for channel,times in groups.items():
            name,path,axis=channel
            obj=scene.objects.get(name)
            if obj is None:raise ValueError('图层已变更，请重新选择')
            guard(obj)
            matches=[c for c in scan(obj) if c.data_path==path and c.array_index==axis]
            if len(matches)!=1:raise ValueError('通道已变更，请重新选择')
            fc=matches[0]
            self.moving.add(fc.as_pointer())
            check_channel(fc)
            if path==spatial.PATH:path_keys.own(obj)
            if self.mode==2:
                # A shared slope has no speed to give at a stop or a turn.
                # Pulling such a key up lets its two sides go.
                keys=fc.keyframe_points
                self.loose.update((channel,j) for j,k in enumerate(keys) if (*channel,k.co.x) in self.selection and pinned(keys,j))
            # Never hold references to individual keys across an FCurve.update().
            data=[(tuple(k.co),tuple(k.handle_left),tuple(k.handle_right),
                   k.handle_left_type,k.handle_right_type,k.interpolation)
                  for k in fc.keyframe_points]
            chosen={j for j,row in enumerate(data) if row[0][0] in times}
            if len(chosen)!=len(times):raise ValueError('关键帧已变更，请重新选择')
            sides={}
            for j in chosen:
                t,v=data[j][0]
                low=data[j-1][0][0]+.01 if j and j-1 not in chosen else -1048574
                high=data[j+1][0][0]-.01 if j+1<len(data) and j+1 not in chosen else 1048574
                self.min_dt=max(self.min_dt,math.ceil(low-t))
                self.max_dt=min(self.max_dt,math.floor(high-t))
                if self.mode!=2:continue
                candidates=[]
                for seg,out in ((j-1,False),(j,True)):
                    if not 0<=seg<len(data)-1:continue
                    typ=data[seg][5]
                    if typ not in ('BEZIER','LINEAR'):continue
                    if seg not in sides:
                        sides[seg]=[speed_profile(data,seg,True),speed_profile(data,seg,False),set()]
                    candidates.append((seg,out,sides[seg][0 if out else 1][1]))
                # The incoming and outgoing speeds can be distinct at a key.
                rates=self.vector_rates.get((name,path,t))
                picked=picks.get((*channel,t))
                primary=(name,path,t)==(meta[1],meta_path,self.origin)
                if (*channel,t) in joined:pass
                elif picked is not None and data[j][3:5]!=('ALIGNED','ALIGNED'):
                    # An earlier click or marquee can select the other side of a different key.
                    candidates=[c for c in candidates if c[1]==picked]
                elif rates and primary and data[j][3:5]!=('ALIGNED','ALIGNED'):
                    side=min(rates,key=lambda out:(abs(58+(rates[out]*self.gains.get((name,path),1.)-view.low)*view.scale-mouse_y),
                             out!=(mouse_x is not None and mouse_x>view.L+(t-view.left)*(view.R-view.L)/view.length)))
                    if len(rates)==2 and rates[True]==rates[False] and len(candidates)==2:
                        moving=[out for seg,out,_ in candidates if data[seg][0][1]!=data[seg+1][0][1]]
                        if len(moving)==1:side=moving[0]
                    candidates=[c for c in candidates if c[1]==side]
                elif (len(candidates)==2 and primary and fc.array_index==view.axis
                        and data[j][3:5]!=('ALIGNED','ALIGNED')):
                    dist=[abs(58+(c[2]*self.fps*self.gains.get((name,path),1.)-view.low)*view.scale-mouse_y) for c in candidates]
                    if abs(dist[0]-dist[1])>1:
                        candidates=[candidates[dist.index(min(dist))]]
                    elif (not lean(data,j,False) and not lean(data,j,True)
                            and level(data[j-1][0][1],v)!=level(v,data[j+1][0][1])):
                        # Both rest on zero. The side that travels is the one to pull up.
                        candidates=[candidates[int(level(data[j-1][0][1],v))]]
                    elif mouse_x is not None:
                        # Coincident but unlocked: left half edits the incoming
                        # side, right half the outgoing. Grips are unambiguous.
                        center=view.L+(t-view.left)*(view.R-view.L)/view.length
                        candidates=[candidates[int(mouse_x>center)]]
                if (*channel,t) in self.selection:
                    for seg,out,_ in candidates:sides[seg][2].add(out)
                    same_track=(name,path,axis)==(meta[1],meta_path,meta_axis)
                    if len(candidates)==1 and not rates and (picked is not None or same_track):
                        seg,out,_=candidates[0]
                        if level(data[seg][0][1],data[seg+1][0][1]):self.over[channel,seg,out]=heading(data,j,out) or 1
            self.tasks.append((fc,channel,chosen,data,sides))
            # A point and its neighbours keep their indices for the duration
            # of a drag. Keep only indices across FCurve.update().
            indices={i for j in chosen for i in (j-1,j,j+1) if 0<=i<len(data)}
            self.neighbours[channel]=sorted(indices)
            if self.mode==1:
                self.fits[channel]=strays(fc.keyframe_points,indices)
        # Linked Scale keeps its proportions, whichever axis curve was grabbed.
        self.leads={}
        if self.mode==1:
            for name,path in {k[:2] for k in groups}:
                if not scale_linked(scene.objects[name],path):continue
                picked={k[2] for k in self.selection if k[:2]==(name,path)}
                axis=self.value_axes.get((name,path))
                if axis not in picked:axis=min(picked)
                rows=next((data for _,channel,_,data,_ in self.tasks if channel==(name,path,axis)),())
                self.leads[name,path]={row[0][0]:row[0][1] for row in rows if (name,path,axis,row[0][0]) in self.selection}
        if self.vector_rates:
            bundles={}
            pulls={}
            for _,channel,_,data,sides in self.tasks:
                for seg,(start,end,active) in sides.items():
                    for out in active:
                        key=(*channel[:2],data[seg+int(not out)][0][0])
                        if key not in self.vector_rates:continue
                        rate=(start if out else end)[1]
                        distance=abs(data[seg+1][0][1]-data[seg][0][1])
                        bundles.setdefault((key,out),{})[channel,seg,out]=(rate,distance)
                        if (key==(meta[1],meta_path,self.origin) or picks.get((*channel,key[2]))==out) and level(data[seg][0][1],data[seg+1][0][1]):
                            j=seg+int(not out)
                            near=j-1 if out else j+1
                            pull=abs(data[near][0][1]-data[j][0][1]) if 0<=near<len(data) else 0.
                            pulls[channel,seg,out]=pull,heading(data,j,out)
            for (key,out),items in bundles.items():
                total=self.vector_rates[key].get(out,0.)/self.fps
                editable=math.hypot(*(v for v,d in items.values()))
                weights=speed_weights(items.values())
                if not any(weights) and all(token in pulls for token in items):
                    # Nothing travels here. Go on the way the property came.
                    weights=speed_weights([(0.,pulls[token][0]) for token in items])
                    self.over.update((token,pulls[token][1]) for token in items)
                for token,weight in zip(items,weights):
                    self.vector_weights[token]=(total,editable,weight)

    def apply(self,dt,dy,previous_dt=0):
        marked=set()
        drawn=dy
        for fc,channel,chosen,data,sides in self.tasks:
            dy=drawn/self.gains.get(channel[:2],1.)
            if (not dt and not previous_dt and channel[:2] not in self.leads
                    and not any((*channel,data[j][0][0]) in self.selection for j in chosen)):
                continue
            keys=fc.keyframe_points
            if len(keys)!=len(data):raise ValueError('关键帧已变更')
            for j in self.neighbours[channel]:
                co,l,r,lt,rt,typ=data[j]
                k=keys[j]
                x,y=co
                tx=dt if j in chosen else 0
                ty=dy if self.mode==1 and (*channel,x) in self.selection else 0.
                if ty and channel[:2] not in self.axes and self.value_axes.get(channel[:2],channel[2])!=channel[2]:ty=0.
                lead=self.leads.get(channel[:2],{}).get(x) if j in chosen else None
                if lead is not None:ty=y*(lead+dy)/lead-y if abs(lead)>1e-8 else dy
                if channel[1]=='color' and ty:ty=min(1.,max(0.,y+ty))-y
                # A path key's value is the number of its point on the path.
                if channel[1]==spatial.PATH:ty=0.
                if k.interpolation!=typ:k.interpolation=typ
                if k.handle_left_type!=lt:k.handle_left_type=lt
                if k.handle_right_type!=rt:k.handle_right_type=rt
                if j in chosen:
                    k.co=(x+tx,y+ty)
                    if (*channel,x) in self.selection:marked.add((*channel,k.co.x))
                # Preserve the temporal influence when the span is stretched.
                lx,rx=l[0]+tx,r[0]+tx
                if self.mode!=1 and j and dt and (j in chosen)!=(j-1 in chosen):
                    lx+=(l[0]-x)*(tx-(dt if j-1 in chosen else 0))/(x-data[j-1][0][0])
                if self.mode!=1 and j+1<len(data) and dt and (j in chosen)!=(j+1 in chosen):
                    rx+=(r[0]-x)*((dt if j+1 in chosen else 0)-tx)/(data[j+1][0][0]-x)
                ly,ry=l[1]+ty,r[1]+ty
                if self.mode==1 and dt:
                    # Translate the grabbed key with its handles. Leave the
                    # far end stationary unless a shorter span clips it.
                    if j and (j in chosen)!=(j-1 in chosen):
                        span=x+tx-data[j-1][0][0]-(dt if j-1 in chosen else 0)
                        ratio=min(1.,span/max(1.e-8,x-l[0]))
                        lx,ly=x+tx+(l[0]-x)*ratio,y+ty+(l[1]-y)*ratio
                    if j+1<len(data) and (j in chosen)!=(j+1 in chosen):
                        span=data[j+1][0][0]+(dt if j+1 in chosen else 0)-x-tx
                        ratio=min(1.,span/max(1.e-8,r[0]-x))
                        rx,ry=x+tx+(r[0]-x)*ratio,y+ty+(r[1]-y)*ratio
                if tuple(k.handle_left)!=(lx,ly):k.handle_left=(lx,ly)
                if tuple(k.handle_right)!=(rx,ry):k.handle_right=(rx,ry)
            if self.mode==2:
                for j,(start,end,active) in sides.items():
                    stretched=dt and (j in chosen)!=(j+1 in chosen)
                    if not stretched and not (dy and active):continue
                    p,q=keys[j],keys[j+1]
                    a,b=data[j][0],data[j+1][0]
                    if p.interpolation=='LINEAR':shape(p,q,('BEZIER',1/3,1/3,1/3,1/3))
                    # Refit the untouched side first, using its ORIGINAL speed
                    # and influence. Only grabbed sides receive mouse Y motion.
                    if stretched:
                        for out,(fraction,rate) in ((True,start),(False,end)):
                            if out not in active and not (self.crossing and (fc.as_pointer(),(b if out else a)[0]) in self.crossing):
                                speed_tangent(p,q,out,fraction,rate,direction=aligned_direction(data,j+int(not out)),
                                              over=lean(data,j+int(not out),out))
                    for out in active:
                        fraction,rate=start if out else end
                        delta=dy/self.fps
                        if (bundle:=self.vector_weights.get((channel,j,out))):
                            total,editable,weight=bundle
                            delta=speed_delta(total,editable,delta)*weight
                        loose=dy and (channel,j+int(not out)) in self.loose
                        flat=level(a[1],b[1])
                        over=0 if loose or not flat else self.over.get((channel,j,out)) or lean(data,j+int(not out),out)
                        if not stretched and flat and not rate and not over:continue
                        anchor=a if out else b
                        if self.crossing and (fc.as_pointer(),anchor[0]) in self.crossing:
                            # A subdivided interval may already overshoot. Keep
                            # the signed tangent and the far handle intact.
                            h=data[j][2] if out else data[j+1][1]
                            slope=(h[1]-anchor[1])/(h[0]-anchor[0]) if h[0]!=anchor[0] else 0.
                            rate=max(0.,rate+delta)
                            sign=math.copysign(1.,slope or b[1]-a[1])
                            k=p if out else q
                            length=abs(h[0]-anchor[0])*(q.co.x-p.co.x)/(b[0]-a[0])
                            reach=max(abs(h[1]-anchor[1]),abs(b[1]-a[1]),1.e-6)
                            if rate:length=min(length,reach/rate)
                            x=k.co.x+(length if out else -length)
                            x=struct.unpack('f',struct.pack('f',x))[0]
                            if x==k.co.x:raise ValueError('手柄距离小于此帧的时间精度')
                            side='handle_right' if out else 'handle_left'
                            setattr(k,side+'_type','FREE')
                            setattr(k,side,(x,k.co.y+sign*rate*(x-k.co.x)))
                        else:
                            target=drag_rate(rate,delta,b[0]-a[0],abs(b[1]-a[1]))
                            if flat:target=max(0.,rate+delta) if over else 0.
                            speed_tangent(p,q,out,fraction,target,protect_other_tangent(p,q,out),
                                          0. if loose else aligned_direction(data,j+int(not out)),over)
                for j in {n for seg in sides for n in (seg,seg+1)}:
                    if data[j][3:5]!=('ALIGNED','ALIGNED') or not joinable(keys,j):continue
                    if dy and (channel,j) in self.loose:
                        k=keys[j]
                        if tangent_rate(k,True) or tangent_rate(k,False):
                            k.handle_left_type=k.handle_right_type='FREE'
                            continue
                    if continuous(keys[j]):continue
                    # Restore the lock after refitting a time span. If only
                    # one side moved, use the untouched side as the reference.
                    source_in=keys[j].handle_right_type!='ALIGNED'
                    fraction=speed_profile(data,j if source_in else j-1,source_in)[0]
                    pair_tangents(keys,j,source_in,fraction)
            if self.mode==1:
                settle(keys,self.fits[channel])
                update_graph_curve(fc,{i for j in chosen for i in (j-1,j) if 0<=i<len(data)-1})
            elif sides:update_graph_curve(fc,sides)
            else:fc.update()
        if drawn:
            for joint in self.joints:joint.follow()
        return marked

    def move(self,dt,dy):
        dt=max(self.min_dt,min(self.max_dt,dt))
        dy=dy*self.unit
        if (dt,dy)==self.last:return None
        previous_dt=self.last[0]
        self.last=dt,dy
        if not dt and not dy:
            self.restore()
            return self.selection.copy()
        if not dt and self.mode==2 and not any(task[4] for task in self.tasks):
            raise ValueError('请选择贝塞尔或线性段的速度点')
        self.changed=True
        return self.apply(dt,dy,previous_dt)

    def restore(self):
        if not self.changed:return
        for fc,channel,chosen,data,sides in self.tasks:
            keys=fc.keyframe_points
            if len(keys)!=len(data):raise ValueError('关键帧已变更')
            for k,(co,l,r,lt,rt,typ) in zip(keys,data):
                if tuple(k.co)!=co:k.co=co
                if k.interpolation!=typ:k.interpolation=typ
                if k.handle_left_type!=lt:k.handle_left_type=lt
                if k.handle_right_type!=rt:k.handle_right_type=rt
                k.handle_left=l
                k.handle_right=r
            fc.update()
            for k,(_,l,r,*_) in zip(fc.keyframe_points,data):
                if tuple(k.handle_left)!=l:k.handle_left=l
                if tuple(k.handle_right)!=r:k.handle_right=r
        for joint in self.joints:joint.restore()
        self.changed=False


def even_axes(obj,path,times=None,write=True):
    """Give every axis of a merged property the influences of its longest axis.

    Each axis keeps its own speed at the keys, so continuity and values stay.
    Returns how many intervals were uneven."""
    segments={}
    tracks=[fc for fc in animated(obj) if fc.data_path==path]
    for fc in tracks:
        keys=fc.keyframe_points
        for j,(p,q) in enumerate(zip(keys,keys[1:])):
            a,b=p.co.x,q.co.x
            if b<=a or p.co.y==q.co.y or p.interpolation not in ('BEZIER','LINEAR'):continue
            if times is not None and not (a in times and b in times):continue
            segments.setdefault((a,b),[]).append((fc,j))
    count=0
    touched={}
    for members in segments.values():
        def travel(item):return abs(item[0].keyframe_points[item[1]+1].co.y-item[0].keyframe_points[item[1]].co.y)
        lead,at=max(members,key=travel)
        if len(members)<2 or lead.keyframe_points[at].interpolation!='BEZIER':continue
        want=[min(1.,tangent_influence(lead.keyframe_points,at+int(not out),not out)) for out in (True,False)]
        jobs=[]
        for fc,j in members:
            keys=fc.keyframe_points
            if keys[j].interpolation!='BEZIER' or fc==lead:continue
            have=[tangent_influence(keys,j+int(not out),not out) for out in (True,False)]
            if any(abs(a-b)>.002 for a,b in zip(have,want)):jobs.append((fc,j))
        count+=bool(jobs)
        if not write:continue
        for fc,j in jobs:
            keys=fc.keyframe_points
            p,q=keys[j],keys[j+1]
            slopes=[tangent_rate(p,False),tangent_rate(q,True)]
            joined=[k for k in (j,j+1) if continuous(keys[k])]
            for out,part,slope in zip((True,False),want,slopes):
                speed_tangent(p,q,out,part,abs(slope),direction=slope)
            touched.setdefault(fc.as_pointer(),(fc,set(),set()))[1].add(j)
            touched[fc.as_pointer()][2].update(joined)
    for fc,indices,joined in touched.values():
        for k in joined:fc.keyframe_points[k].handle_left_type=fc.keyframe_points[k].handle_right_type='ALIGNED'
        update_graph_curve(fc,indices)
        fc.id_data.update_tag()
    return count


class VectorGrip:
    precise=False
    constraint=None
    def __init__(self,view,scene,cmd,members,width,speed,owner=None,cache=None):
        owner=owner or view.obj
        self.parts=[HandleDrag(view,scene,cmd,j,ci,alone=False,owner=owner,cache=cache) for ci,j in members]
        for g in self.parts:g.vector=True
        lead=self.parts[0]
        self.joints=joints(lead,[fc for fc in animated(scene.objects[owner]) if fc.data_path==lead.fc.data_path])
        for joint,far in self.joints:
            for g in self.parts:joint.adopt(g.twin if far else g)
        self.range=self.parts[0].range
        self.width=width
        self.last=(0.,0.)
        self.weights=speed_weights([(g.y,g.travel) for g in self.parts])
        self.total=speed*scene.render.fps_base/scene.render.fps
        self.editable=math.hypot(*(g.y for g in self.parts))
        # The grip stands for one influence. Axes that started elsewhere join
        # it, or their separate easings would add up to a crooked speed curve.
        lead=self.parts[0].influence
        self.shifts=[g.direction*(lead-g.influence)*g.span/g.dx for g in self.parts]
        self.lead=lead
        self.average=math.hypot(*(g.travel for g in self.parts))/self.parts[0].span
        self.snap=self.snapped=0
        self.mirror=self.mirrored=False

    @property
    def loosened(self):
        return any(g.loosened for g in self.parts)

    @property
    def changed(self):
        return any(g.changed for g in self.parts)

    def move(self,dx,dy):
        if self.mirrored:
            for joint,_ in self.joints:joint.restore()
        self.last=dx,dy
        self.snapped=self.snap
        self.mirrored=self.mirror
        for g in self.parts:g.mirror=self.mirror
        step=self.parts[0].dy
        self.constraint=graph_view.snap_axis(self.constraint,dx,dy) if self.snap else None
        if self.snap and (dx or dy):
            # One direction at a time, with stops at round influences and at
            # round shares of the average speed.
            for g in self.parts:g.slip=0.
            grid=self.snap/100
            if self.constraint=='X':
                way=self.parts[0].direction
                lead=min(1.,max(.001,grid*round((self.lead+way*dx/self.width)/grid)))
                dx,dy=way*(lead-self.lead)*self.width,0.
            else:
                unit=grid*self.average
                dx=0.
                if unit:dy=(max(0.,unit*round((self.total+dy*step)/unit))-self.total)/step
        elif abs(dy)<2 and abs(dx)>4 and not getattr(self,'precise',False):dy=0.
        delta=speed_delta(self.total,self.editable,dy*step)
        still=dx==dy==0 and all(abs(g.slip)<1e-7 for g in self.parts)
        for g,w,shift in zip(self.parts,self.weights,self.shifts):
            g.move(dx*g.span/(self.width*g.dx)+(0. if still else shift),delta*w/step)
        for joint,far in self.joints:
            if self.changed and (self.mirror or not far):joint.follow()
            else:joint.restore()

    def restore(self):
        for g in self.parts:g.restore()
        for joint,_ in self.joints:joint.restore()

def joints(grip,tracks):
    """[(Joint, whether it is at the far end)] for the two keys of a speed handle's interval."""
    if not grip.cmd.startswith('speed'):return []
    keys=grip.fc.keyframe_points
    result=[]
    for g,far in (grip,False),(grip.twin,True):
        joint=Joint.find(tracks,keys[g.center].co.x,g.incoming)
        if joint:result.append((joint,far))
    return result

class HandleDrag:
    precise=False
    constraint=None
    joints=()
    over=pace=0.
    through=False       # A continuous key keeps its speed into a level interval
    def __init__(self,view,scene,cmd,index,ci=None,twin=True,alone=True,owner=None,cache=None):
        name=owner or view.obj
        obj=scene.objects[name]
        if ci is None:ci=view.idx
        if cache is None:cache={}
        if name not in cache:
            guard(obj)
            cache[name]=animated(obj)
        fc=cache[name][ci]
        if (name,ci) not in cache:
            check_channel(fc)
            cache[name,ci]=[(k.handle_left_type,k.handle_right_type,tuple(k.handle_left),tuple(k.handle_right)) for k in fc.keyframe_points]
        self.fc=fc
        self.index=index
        self.cmd=cmd
        self.changed=False
        self.range=(view.low,view.low+max(1,view.H-RULER_HEIGHT-84)/view.scale)
        self.dx=view.length/max(1,view.R-view.L)
        self.dy=1/(view.scale*getattr(view,'gains',{}).get((obj.name,fc.data_path),1.))
        keys=fc.keyframe_points
        p,q=keys[index],keys[index+1]
        # FCurve.update may reallocate Keyframe RNA. Only keep numeric copies.
        self.original=cache[name,ci]
        self.interpolation=p.interpolation
        u,h=(p,p.handle_right) if cmd in ('out','speedout') else (q,q.handle_left)
        self.x,self.y=h
        self.incoming=cmd in ('in','speedin')
        self.center=index+int(self.incoming)
        self.peers=[]
        self.linked=joinable(keys,self.center) and continuous(u)
        self.held=held(keys,self.center)
        self.loosened=self.pinned=False
        self.signed_rate=tangent_rate(u,self.incoming) if self.linked else 0.
        if self.linked and not self.signed_rate:
            self.signed_rate=u.co.y-keys[self.center-1].co.y or keys[self.center+1].co.y-u.co.y
        if self.linked:
            self.partner=tangent_influence(keys,self.center,not self.incoming)
        self.slip=0.
        if cmd.startswith('speed'):
            span=q.co.x-p.co.x
            _,travel=speed_ruler(span/self.dx)
            self.dx=span/travel
            self.span=span
            self.travel=abs(q.co.y-p.co.y)
            self.direction=1 if cmd=='speedout' else -1
            influence=speed_influence(span,abs(q.co.y-p.co.y),h.x-u.co.x,h.y-u.co.y)
            self.x=u.co.x+influence*span*(1 if cmd=='speedout' else -1)
            self.influence=influence
            self.pinned=pinned(keys,self.center)
            slope=(h.y-u.co.y)/(h.x-u.co.x) if abs(h.x-u.co.x)>1e-6 else 0.
            frame_time=scene.render.fps_base/scene.render.fps
            self.y=abs(slope)
            self.dy*=frame_time
            if level(p.co.y,q.co.y):
                rows=[(tuple(k.co),tuple(k.handle_left),tuple(k.handle_right)) for k in keys[max(0,index-1):index+3]]
                self.over=heading(rows,self.center-max(0,index-1),not self.incoming) or 1
                near=self.center+(1 if self.incoming else -1)
                if 0<=near<len(keys):self.pace=abs(keys[near].co.y-u.co.y)/abs(keys[near].co.x-u.co.x)
            if self.linked and self.held and (self.over or not level(h.y,u.co.y)):
                self.through=True
                self.held=self.pinned=False
        else:
            self.peers=[(other,ratio,[(k.interpolation,k.handle_left_type,k.handle_right_type,tuple(k.handle_left),tuple(k.handle_right))
                                      for k in other.keyframe_points]) for other,ratio in scale_peers(obj,fc)]
            self.anchor=tuple(u.co)
            self.grip=value_grip((self.x-u.co.x)/self.dx,(self.y-u.co.y)/self.dy,1 if cmd=='out' else -1)
        self.last=(0.,0.)
        self.snap=self.snapped=0
        self.angle=None
        # Ctrl gives the other end of the interval the same shape.
        self.mirror=self.mirrored=False
        other={'out':'in','in':'out','speedout':'speedin','speedin':'speedout'}[cmd]
        self.twin=HandleDrag(view,scene,other,index,ci,False,owner=name,cache=cache) if twin else None
        if twin and alone:
            self.joints=joints(self,[fc])
            for joint,far in self.joints:joint.adopt(self.twin if far else self)

    def move(self,dx,dy):
        if (dx,dy)==self.last and self.snap==self.snapped and self.mirror==self.mirrored:return
        self.step(dx,dy)
        for joint,far in self.joints:
            if self.changed and (self.mirror or not far):joint.follow()

    def step(self,dx,dy):
        # The far end starts over, or letting go of Ctrl would leave it changed.
        if self.mirrored:self.restore()
        self.last=dx,dy
        self.snapped=self.snap
        self.mirrored=self.mirror
        previous=self.angle
        self.angle=None
        if self.snap:self.slip=0.
        if dx==dy==0 and abs(self.slip)<1e-7:
            self.restore()
            if self.mirror:self.reflect(self.x,self.y)
            return
        keys=self.fc.keyframe_points
        if len(keys)!=len(self.original):raise ValueError('关键帧已变更，请重新拖动')
        self.changed=True
        x=self.x+dx*self.dx
        y=self.y+dy*self.dy
        if self.cmd.startswith('speed'):
            grid=self.snap/100
            self.constraint=graph_view.snap_axis(self.constraint,dx,dy) if self.snap else None
            if self.constraint=='X':
                way=self.direction
                x+=way*self.span*(grid*round((self.influence+way*dx*self.dx/self.span)/grid)-self.influence)-dx*self.dx
                dy=0
            elif self.snap:
                x=self.x
                unit=self.rate_step(grid)
                if unit:dy=(max(0.,unit*round((self.y+dy*self.dy)/unit))-self.y)/self.dy
            elif abs(dy)<2 and abs(dx)>4 and not (getattr(self,'vector',False) or getattr(self,'precise',False)):dy=0
            if self.over:y=max(0.,self.y+dy*self.dy)
            else:y=drag_rate(self.y,dy*self.dy,self.span,self.travel) if dy or not self.pinned else 0.
            anchor=keys[self.index+(self.direction<0)].co.x
            # Discard overtravel at either stop so reversing direction responds
            # immediately. A handle gesture never changes the key time.
            dist=(x-self.slip-anchor)*self.direction
            x0=anchor+self.direction*min(self.span,max(.001*self.span,dist))
            self.slip=x-x0
            x=x0
        else:
            # Keep value handles in the interval, discard travel beyond a
            # stop immediately and allow vertical overshoot in value space.
            p,q=keys[self.index],keys[self.index+1]
            gx,gy=self.grip
            ax,ay=self.anchor
            low,high=(p.co.x-ax)/self.dx,(q.co.x-ax)/self.dx
            way=1 if self.cmd=='out' else -1
            if self.snap:
                tx,ty,self.angle=snap_grip(gx+dx,gy+dy,way,high if way>0 else -low,self.snap,previous)
                tx,ty=value_grip(tx,ty,way,True)
                y=ay+ty*self.dy if self.angle else ay
            else:
                tx=min(high,max(low,gx+dx-self.slip))
                self.slip=gx+dx-tx
                tx,ty=value_grip(tx,gy+dy,way,True)
                y=ay if self.held and abs(dy)<2 and not self.precise else ay+ty*self.dy
            x=ax+tx*self.dx
        self.place(x,y)
        if self.mirror:self.reflect(x,y)

    def rate_step(self,grid):return grid*(self.pace if self.over else self.travel/self.span)

    def reflect(self,x,y):
        """Same influence and speed at the far end: a point reflection on the value graph."""
        self.changed=True
        self.twin.over=self.over
        keys=self.fc.keyframe_points
        p,q=keys[self.index],keys[self.index+1]
        start,end=p.co.x,q.co.x
        if not self.cmd.startswith('speed'):
            self.twin.place(start+end-x,p.co.y+q.co.y-y)
            return
        # Both ends cannot reach across the whole interval. Stop them together.
        span=end-start
        if y and self.travel:
            reach=min(span,self.travel/y)
            most=min(1.,.995*span/reach,.925*self.travel/(y*reach))
        else:most=.995
        anchor=start if self.direction>0 else end
        x=anchor+self.direction*min(most*span,(x-anchor)*self.direction)
        self.place(x,y)
        self.twin.place(start+end-x,y)
        # The old far tangent may have limited the first pass.
        self.place(x,y)

    def place(self,x,y):
        keys=self.fc.keyframe_points
        loose=self.pinned and y>0 if self.cmd.startswith('speed') else self.held and y!=self.anchor[1]
        if self.pinned or self.held:
            # At a stop or a turn the shared slope is zero. Pulling one side up
            # frees it and leaves the other side at rest.
            k=keys[self.center]
            _,_,left,right=self.original[self.center]
            k.handle_left_type=k.handle_right_type='FREE'
            k.handle_left,k.handle_right=(left[0],k.co.y),(right[0],k.co.y)
            if not loose:k.handle_left_type=k.handle_right_type='ALIGNED'
        self.loosened=loose
        set_handle(keys[self.index],keys[self.index+1],self.cmd,x,y,0. if loose else self.signed_rate,self.over)
        if loose:update_graph_curve(self.fc,(self.center-1,self.center))
        elif self.linked:
            pair_tangents(keys,self.center,self.incoming,self.partner,self.through)
            update_graph_curve(self.fc,(self.center-1,self.center))
        else:update_graph_curve(self.fc,(self.index,))
        # Linked Scale is one curve: a single stretched axis would deform the layer.
        for other,ratio,_ in self.peers:
            for j in range(max(0,self.center-1),min(len(keys),self.center+2)):
                p,q=self.fc.keyframe_points[j],other.keyframe_points[j]
                if q.interpolation!=p.interpolation:q.interpolation=p.interpolation
                q.handle_left_type,q.handle_right_type=p.handle_left_type,p.handle_right_type
                q.handle_left=(p.handle_left.x,p.handle_left.y*ratio)
                q.handle_right=(p.handle_right.x,p.handle_right.y*ratio)
            other.update()

    def restore(self):
        if not self.changed:return
        keys=self.fc.keyframe_points
        if len(keys)!=len(self.original):raise ValueError('关键帧已变更')
        for other,_,rows in self.peers:
            for k,(typ,lt,rt,l,r) in zip(other.keyframe_points,rows):
                k.interpolation=typ
                k.handle_left_type,k.handle_right_type=lt,rt
                k.handle_left,k.handle_right=l,r
            other.update()
        keys[self.index].interpolation=self.interpolation
        for k,(lt,rt,l,r) in zip(keys,self.original):
            if k.handle_left_type!=lt:k.handle_left_type=lt
            if k.handle_right_type!=rt:k.handle_right_type=rt
            if tuple(k.handle_left)!=l:k.handle_left=l
            if tuple(k.handle_right)!=r:k.handle_right=r
        self.fc.update()
        # Recalculation can round an aligned handle. Reacquire keys and put back
        # the original float coordinates without triggering another alignment pass.
        for k,(_,_,l,r) in zip(self.fc.keyframe_points,self.original):
            if tuple(k.handle_left)!=l:k.handle_left=l
            if tuple(k.handle_right)!=r:k.handle_right=r
        for joint,_ in self.joints:joint.restore()
        self.changed=False

class GripGroup:
    """Drag the same side of selected keys by a common fraction of each interval."""
    snapped=snap=0
    precise=mirror=mirrored=False
    last=(0.,0.)

    def __init__(self,grips):
        self.grips=grips
        self.lead=grips[0]
        self.range=self.lead.range
        def width(g):
            if isinstance(g,VectorGrip):return g.width
            keys=g.fc.keyframe_points
            return (keys[g.index+1].co.x-keys[g.index].co.x)/g.dx
        base=width(self.lead)
        self.ratios=[width(g)/base for g in grips]

    @property
    def changed(self):return any(g.changed for g in self.grips)
    @property
    def loosened(self):return any(g.loosened for g in self.grips)
    @property
    def angle(self):return self.lead.angle
    @property
    def fc(self):return self.lead.fc

    def move(self,dx,dy):
        # Restoring one mirrored handle can restore its entire channel. Do that
        # before applying any peer, including peers on the same F-curve.
        if self.mirrored:
            self.restore()
            for g in self.grips:
                g.mirrored=False
                for part in getattr(g,'parts',(g,)):
                    part.mirrored=False
                    part.last=None
        self.last=dx,dy
        self.snapped,self.mirrored=self.snap,self.mirror
        value=not isinstance(self.lead,VectorGrip) and not self.lead.cmd.startswith('speed')
        for g,factor_ in zip(self.grips,self.ratios):
            g.precise,g.snap,g.mirror=self.precise,self.snap,self.mirror
            if value and g is not self.lead and (dx or dy):
                # Short tangents are visually extended. Apply the actual edit
                # from the lead, then convert back to each peer's grip space.
                lead=self.lead
                k=lead.fc.keyframe_points[lead.center]
                h=k.handle_left if lead.incoming else k.handle_right
                gx=(g.x-g.anchor[0])/g.dx+(h.x-lead.x)/lead.dx*factor_
                gy=(g.y-g.anchor[1])/g.dy+(h.y-lead.y)/lead.dy
                tx,ty=value_grip(gx,gy,-1 if g.incoming else 1)
                g.slip=0.
                g.move(tx-g.grip[0],ty-g.grip[1])
            else:g.move(dx*factor_,dy)

    def restore(self):
        for g in reversed(self.grips):g.restore()


def make_grip(view,scene,meta):
    """Only displayed, selected grips participate. Validate every layer before editing."""
    cache={}
    properties=set()
    def make(item):
        cmd,slot,name,ci=item
        bundle=view.group_handles.get(item[:2])
        if bundle:part=VectorGrip(view,scene,cmd,*bundle,owner=name,cache=cache)
        else:part=HandleDrag(view,scene,cmd,slot,ci,owner=name,cache=cache)
        properties.add((name,cache[name][ci].data_path))
        return part
    grip=make(meta)
    if view.batch_grips and meta in view.grip_ids:
        others=[make(m) for m in view.grip_ids if m!=meta and m[0]==meta[0]]
        if others:grip=GripGroup([grip,*others])
    grip.properties=properties
    grip.owners={name for name,_ in properties}
    return grip


class EaseKey:
    """The part of a keyframe that a handle drag touches, for a curve that is on no layer."""
    def __init__(self,*co):
        self.co=self.left=self.right=Vector(co)
        self.interpolation='BEZIER'
        self.handle_left_type=self.handle_right_type='FREE'
    @property
    def handle_left(self):return self.left
    @handle_left.setter
    def handle_left(self,v):self.left=Vector(v)
    @property
    def handle_right(self):return self.right
    @handle_right.setter
    def handle_right(self,v):self.right=Vector(v)

class EaseDrag(HandleDrag):
    """The graph editor's own handle drag, on the sidebar's curve between two keys.
    width is the plot's in pixels, rise the pixels for 100 % of value or of average speed."""
    SPAN=100.
    def __init__(self,curve,cmd,width,rise,twin=True,keys=None):
        n=self.SPAN
        if keys is None:
            keys=[EaseKey(0.,0.),EaseKey(n,n)]
            keys[0].handle_right=curve[0]*n,curve[1]*n
            keys[1].handle_left=curve[2]*n,curve[3]*n
        self.fc=SimpleNamespace(keyframe_points=keys)
        self.index,self.cmd=0,cmd
        self.original=[(tuple(k.left),tuple(k.right)) for k in keys]
        p,q=keys
        self.incoming=cmd in ('in','speedin')
        self.center=int(self.incoming)
        u,h=(q,q.left) if self.incoming else (p,p.right)
        self.changed=self.linked=self.held=self.pinned=self.loosened=self.precise=False
        self.peers=[]
        self.signed_rate=self.slip=0.
        self.x,self.y=h
        self.dx,self.dy=n/width,n/rise
        if cmd.startswith('speed'):
            self.dx=n/speed_ruler(width)[1]
            self.dy=1/rise
            self.span=self.travel=n
            self.direction=-1 if self.incoming else 1
            self.influence=speed_influence(n,n,h.x-u.co.x,h.y-u.co.y)
            self.x=u.co.x+self.influence*n*self.direction
            self.y=abs((h.y-u.co.y)/(h.x-u.co.x)) if abs(h.x-u.co.x)>1e-6 else 0.
        else:
            self.anchor=tuple(u.co)
            self.grip=value_grip((h.x-u.co.x)/self.dx,(h.y-u.co.y)/self.dy,-1 if self.incoming else 1)
        self.last=(0.,0.)
        self.snap=self.snapped=0
        self.angle=None
        self.mirror=self.mirrored=False
        other={'out':'in','in':'out','speedout':'speedin','speedin':'speedout'}[cmd]
        self.twin=EaseDrag(curve,other,width,rise,False,keys) if twin else None

    def rate_step(self,grid):
        # The plot is small: 5 % would be a few pixels and feel like no snap at all.
        return next((n/100 for n in (5,10,25,50,100,250,500,1000,2500,5000) if n/100>=11*self.dy),100.)

    @property
    def curve(self):
        p,q=self.fc.keyframe_points
        return p.right.x/self.SPAN,p.right.y/self.SPAN,q.left.x/self.SPAN,q.left.y/self.SPAN

    def place(self,x,y):set_handle(*self.fc.keyframe_points,self.cmd,x,y)

    def restore(self):
        for k,(left,right) in zip(self.fc.keyframe_points,self.original):k.handle_left,k.handle_right=left,right
        self.changed=False


# pm_label is a one-based index saved in the blend. Append, never reorder.
LABELS=('cc5752','e59a49','e7c661','a6bd65','53b785','53bbc1',
        '639cda','8077d3','b87ec6','dc81a0','ad9878','93979e',
        'b53838','e4db48','a8cac7','e6bbc8','a9a9ca','e9c29e','b3c7b4','5065be',
        '4ba747','8e2c97','ed9607','7f452a','f46cd7','3da2a5','a89577','1e3d1d')
LABEL_NAMES=('珊瑚红','杏橙','金黄','黄绿','薄荷绿','湖蓝','天蓝','蓝紫','淡紫','玫瑰粉','浅棕','银灰',
             '红色','黄色','水蓝','粉色','薰衣草','桃色','海沫绿','蓝色','绿色','紫色','橙色','棕色',
             '品红','青色','砂岩色','深绿')
LABEL_ORDER=(*range(13,len(LABELS)+1),*range(1,13))

@lru_cache(maxsize=80)
def label_strip(col,selected):
    # Control luminance separately from hue so a selected dark label still
    # stands out among unselected yellow or pastel strips.
    r,g,b=rgb(col)[:3]
    level=.213*r+.715*g+.072*b
    target=(.415+.225*level) if selected else (.16+.32*level)
    chroma=min(.82 if selected else .62, (1-target)/max(.001,max(r,g,b)-level),
               target/max(.001,level-min(r,g,b)))
    return tuple(target+(v-level)*chroma for v in (r,g,b))+(1.,)

def layer_color(obj):
    if obj.pm_label:return LABELS[obj.pm_label-1]
    return {'LIGHT':'light_icon','CAMERA':'camera_icon','EMPTY':'empty_icon'}.get(obj.type,'object_icon')

def bind_parent(ctx,child,target):
    if child.parent==target:return
    if child.parent and child.parent_type!='OBJECT':raise ValueError('请先处理骨骼或顶点父级')
    if child.constraints:raise ValueError('请先处理子物体的约束')
    if target and (target==child or target in child.children_recursive):raise ValueError('不能循环绑定')
    ctx.view_layer.update()
    world=child.matrix_world.copy()
    old=child.parent
    inv=child.matrix_parent_inverse.copy()
    basis=child.matrix_basis.copy()
    if target:
        try:offset=target.matrix_world.inverted()
        except ValueError:raise ValueError('父级缩放为零，无法保持位置')
        if old:offset=offset @ old.matrix_world @ inv
        child.parent=target
        child.matrix_parent_inverse=offset
    else:
        # Unbinding an animated object must never silently change its keys.
        paths={p for p,_,_ in props(child)}-{'color'}
        moving=any(c.data_path in paths for c in animated(child))
        if moving and any(abs(a-b)>1.e-5 for r,t in zip(world,basis) for a,b in zip(r,t)):
            raise ValueError('解除会改变动画，请回到绑定时的父级姿态再解除')
        child.parent=None
        if not moving:child.matrix_world=world
    ctx.view_layer.update()
    if any(abs(a-b)>1.e-4*max(1.,abs(a)) for r,t in zip(world,child.matrix_world) for a,b in zip(r,t)):
        child.parent=old
        child.matrix_parent_inverse=inv
        if not target and not moving:child.matrix_basis=basis
        ctx.view_layer.update()
        raise ValueError('无法保持世界变换，已取消')


def insert_sweep(scene,rows):
    # One operation for the whole stroke. Resolve by name again at commit,
    # and fill only missing components, including partially keyed vectors.
    frame=scene.frame_current+scene.frame_subframe
    jobs={}
    for name,path,axis in rows:
        jobs.setdefault(name,[]).append((path,axis))
    changed=False
    skipped=set()
    for name,targets in jobs.items():
        obj=scene.objects.get(name)
        if not obj:continue
        try:guard(obj)
        except ValueError:
            skipped.add(name)
            continue
        existing={(c.data_path,c.array_index) for c in curves(obj)
                  if any(abs(p.co.x-frame)<.0001 for p in c.keyframe_points)}
        valid={p for p,_,_ in props(obj)}
        for path,axis in targets:
            if path not in valid:continue
            indices=[3] if path=='color' else range(len(getattr(obj,path))) if axis<0 else [axis]
            for i in indices:
                if (path,i) in existing or fx.blocked(obj,path,i):continue
                try:
                    if path=='color':opacity(obj)
                    if not defaults.insert_key(obj,path,i,frame):
                        raise ValueError('插帧失败')
                    existing.add((path,i))
                    changed=True
                except (RuntimeError,ValueError,TypeError):
                    skipped.add(name)
    if changed:refresh(scene)
    return changed,skipped


def value_refit(obj,path,frame):
    """Remember how the tangents fit. The result refits the channels whose value changed."""
    before=[(fc.array_index,fc.evaluate(frame),strays_at(fc)) for fc in curves(obj) if fc.data_path==path and fc.keyframe_points]
    def run():
        for index,value,fits in before:
            fc=next((c for c in curves(obj) if c.data_path==path and c.array_index==index),None)
            if fc and not level(fc.evaluate(frame),value):settle_at(fc,fits)
    return run


class ValuePreview:
    """Write the value being dragged into the curves so the graph follows, then take it back.

    The release goes through the normal edit, so this never decides the result."""
    def __init__(self,obj,path,axis,frame,grouped):
        self.obj,self.path,self.frame=obj,path,frame
        linked=grouped and path!='color' and not fx.blocked(obj,path,-1) or scale_linked(obj,path)
        self.saved=[]
        for fc in curves(obj):
            if fc.data_path!=path or not fc.keyframe_points or not (linked or fc.array_index==axis):continue
            if fc.lock or fc.mute or fc.modifiers or fc.sampled_points or fc.id_data.library:continue
            self.saved.append((fc.array_index,[key_data(k) for k in fc.keyframe_points]))
        self.written=False

    def track(self,index):
        return next((c for c in curves(self.obj) if c.data_path==self.path and c.array_index==index),None)

    def write(self):
        self.restore()
        if not self.saved:return
        self.written=True
        refit=value_refit(self.obj,self.path,self.frame)
        for index,_ in self.saved:defaults.insert_key(self.obj,self.path,index,self.frame)
        refit()

    def restore(self):
        if not self.written:return
        self.written=False
        for index,rows in self.saved:
            fc=self.track(index)
            if not fc:continue
            keys=fc.keyframe_points
            if len(keys)>len(rows):
                times={row[0][0] for row in rows}
                for j in range(len(keys)-1,-1,-1):
                    if keys[j].co.x not in times:keys.remove(keys[j],fast=True)
            if len(keys)==len(rows):motion.restore(fc,rows)


class PM_Edit(bpy.types.Operator):
    bl_idname='pm.edit'
    bl_label='PotatoKey 编辑'
    bl_options={'UNDO','INTERNAL'}
    name_id:StringProperty()
    cmd:StringProperty()
    idx:IntProperty()
    key:IntProperty()
    delta:IntProperty()
    x:FloatProperty()
    y:FloatProperty()
    grouped:BoolProperty()
    value:StringProperty()
    def execute(self,ctx):
        result=self.perform(ctx)
        if 'FINISHED' in result:path_keys.seat_all(ctx.scene)
        return result

    def perform(self,ctx):
        global clip,values
        s=ctx.scene
        o=s.objects.get(self.name_id)
        op=self.cmd
        t=s.frame_current
        try:
            if op=='insert_sweep':
                changed,skipped=insert_sweep(s,json.loads(self.value))
                if skipped:self.report({'WARNING'},'部分属性无法打帧：'+', '.join(sorted(skipped)))
                return {'FINISHED'} if changed else {'CANCELLED'}
            if op in ('multi_shift','multi_f9','multi_fin','multi_fout','multi_delete',
                      'multi_point_auto','multi_point_linear'):
                selected_edit(s,json.loads(self.value),op[6:],self.delta)
                refresh(s)
                return {'FINISHED'}
            if op=='remove_slider':
                remove_slider(o,self.value)
                return {'FINISHED'}
            if op=='reset_span':
                return {'FINISHED'} if reset_spans(s,json.loads(self.value)) else {'CANCELLED'}
            if op=='force_reset_span':
                return {'FINISHED'} if reset_spans(s,json.loads(self.value),force=True) else {'CANCELLED'}
            if op=='delete_markers':
                # Resolve the entire batch before mutating any collection.
                pending={tuple(row) for row in json.loads(self.value)}
                if not pending or not s.is_editable:raise ValueError('标记不可编辑')
                jobs=[]
                owners={k[0] for k in pending}
                for obj in ([None] if 0 in owners else [])+[o for o in (*s.objects,*s.collection.children_recursive) if o.session_uid in owners]:
                    uid=obj.session_uid if obj else 0
                    markers=obj.pm_tags if obj else s.timeline_markers
                    for i in reversed(range(len(markers))):
                        marker=markers[i]
                        token=(uid,marker.frame,marker.as_pointer())
                        if token not in pending:continue
                        if obj and not tag_open(obj):
                            raise ValueError('图层已锁定或不可编辑')
                        if not obj and (marker.camera or s.tool_settings.lock_markers):
                            raise ValueError('保留摄像机标记和锁定的标记')
                        jobs.append((markers,i if obj else marker))
                        pending.remove(token)
                if pending:raise ValueError('标记已改变，请重新选择')
                for collection,index in jobs:collection.remove(index)
                return {'FINISHED'}
            if op=='marker':
                if s.tool_settings.lock_markers:raise ValueError('标记已锁定')
                m=next((m for m in s.timeline_markers if m.frame==t),None)
                if m:
                    if self.value:m.name=self.value
                    elif m.camera:raise ValueError('保留摄像机标记')
                    else:s.timeline_markers.remove(m)
                elif self.value:s.timeline_markers.new(self.value,frame=t)
                return {'FINISHED'}
            if op=='range' and not o:raise ValueError('请先选择图层')
            if op=='work_bounds':
                a,b=json.loads(self.value)
                if a>b:raise ValueError('工作区范围无效')
                workarea.set_work(s,a,b)
                return {'FINISHED'}
            if op in ('B','N','range'):
                a,b=span(o,s) if op=='range' else ((t,max(t,s.frame_end)) if op=='B' else (min(t,s.frame_start),t))
                workarea.set_work(s,a,b)
                return {'FINISHED'}
            if not o:raise ValueError('请选择对象')
            if op=='matte':
                warning=matte.apply(ctx,*json.loads(self.value))
                if warning:self.report({'INFO'},warning)
                return {'FINISHED'}
            if op=='layers_order':
                names=json.loads(self.value)
                if len(names)!=len(s.objects) or set(names)!=set(s.objects.keys()):raise ValueError('图层已变更')
                motion.store_order(s,names)
                return {'FINISHED'}
            if op=='layers_regroup':
                folders.place(ctx,json.loads(self.value))
                return {'FINISHED'}
            if op=='layers_parent':
                names,target=json.loads(self.value)
                children=[s.objects.get(n) for n in names]
                parent=s.objects.get(target)
                if not children or None in children or (target and not parent):raise ValueError('图层已变更')
                for child in children:
                    guard(child)
                    if parent and (parent==child or parent in child.children_recursive):raise ValueError('不能循环绑定')
                ctx.view_layer.update()
                saved=[(c,c.parent,c.matrix_parent_inverse.copy(),c.matrix_basis.copy()) for c in children]
                try:
                    for child in children:bind_parent(ctx,child,parent)
                except Exception:
                    for c,prev,inv,basis in saved:
                        if c.parent!=prev:
                            c.parent=prev
                            c.matrix_parent_inverse=inv
                            if not parent:c.matrix_basis=basis
                    ctx.view_layer.update()
                    raise
                return {'FINISHED'}
            if op=='even_axes':
                rows=json.loads(self.value)
                for name,path,times in rows:
                    guard(s.objects[name])
                    for fc in animated(s.objects[name]):
                        if fc.data_path==path:check_channel(fc)
                if not sum(even_axes(s.objects[name],path,times and set(times)) for name,path,times in rows):
                    raise ValueError('各轴缓动已经一致')
                refresh(s)
                return {'FINISHED'}
            if op in ('layers_lock','layers_hide','layers_shy'):
                targets=[ctx.view_layer.objects.get(n) for n in json.loads(self.value)]
                if not targets or any(ob is None or not ob.is_editable for ob in targets):
                    raise ValueError('图层已变更或不可编辑')
                if op=='layers_lock':
                    locked=not o.pm_lock if self.grouped else not all(ob.pm_lock for ob in targets)
                    for ob in targets:ob.pm_lock=locked
                elif op=='layers_shy':
                    for ob in targets:ob.pm_shy=bool(self.delta)
                else:
                    hide=not o.hide_get() if self.grouped else not all(ob.hide_get() for ob in targets)
                    for ob in targets:ob.hide_set(hide)
                return {'FINISHED'}
            if op=='eye':
                o.hide_set(not o.hide_get())
                return {'FINISHED'}
            if op=='lock':
                o.pm_lock=not o.pm_lock
                return {'FINISHED'}
            if op=='scale_link':
                if self.value not in SCALE_LINKS:return {'CANCELLED'}
                if o.library or o.pm_lock:raise ValueError('请先解锁图层或独立化链接对象')
                setattr(o,SCALE_LINKS[self.value],not scale_linked(o,self.value))
                return {'FINISHED'}
            if op=='labels':
                selected=[s.objects.get(n) for n in json.loads(self.value)]
                targets=[v for v in selected if v and v.is_editable and not v.pm_lock]
                if not targets:raise ValueError('没有可编辑图层')
                for ob in targets:ob.pm_label=self.delta
                if len(targets)<len(selected):self.report({'INFO'},'已跳过锁定或只读图层')
                return {'FINISHED'}
            if op in ('label','rename'):
                if o.library or o.pm_lock:raise ValueError('请先解锁图层或独立化链接对象')
                if op=='label':o.pm_label=self.delta
                else:
                    name=self.value.strip()
                    if not name:raise ValueError('图层名称不能为空')
                    o.name=name
                return {'FINISHED'}
            if op=='default_key':
                defaults.edit(o,self.value,s.frame_current_final)
                refresh(s)
                return {'FINISHED'}
            if op=='channel_set':
                edit=ChannelAdjustment(o,self.value,self.delta,s)
                try:edit.apply(self.x)
                except Exception:
                    edit.restore()
                    raise
                if edit.backup is None:return {'CANCELLED'}
                ctx.view_layer.update()
                return {'FINISHED'}
            # A strip checks each of its layers itself.
            if op not in ('copy','copyval','move','left','right','stagger'):guard(o)
            if op=='channel_insert':
                tracks=[fc for fc in animated(o) if (fc.data_path,fc.array_index)==(self.value,self.delta)]
                if len(tracks)!=1:raise ValueError('通道已变更，请重新选择')
                fc=tracks[0]
                check_channel(fc)
                owner=fc.owner if isinstance(fc,RelatedCurve) else o
                path=fc.curve.data_path if isinstance(fc,RelatedCurve) else fc.data_path
                raw=owner.path_resolve(path)
                index=self.delta if hasattr(raw,'__len__') else -1
                if not defaults.insert_key(owner,path,index,t+s.frame_subframe):raise ValueError('插帧失败')
                refresh(s)
                return {'FINISHED'}
            if op=='continuous':
                path,axis,frame,enable=json.loads(self.value)
                targets=list(join_targets(animated(o),path,axis,frame))
                if not targets:raise ValueError('请重新选择曲线')
                for fc,j in targets:check_channel(fc)
                saved=[]
                try:
                    for fc,j in targets:
                        saved.append((fc,[key_data(k) for k in fc.keyframe_points]))
                        set_continuous(fc,j,enable)
                except Exception:
                    for fc,rows in saved:
                        for k,row in zip(fc.keyframe_points,rows):write_key(k,row,row[0][0])
                        fc.update()
                        for k,(_,l,r,_) in zip(fc.keyframe_points,rows):
                            k.handle_left=l
                            k.handle_right=r
                        fc.id_data.update_tag()
                    raise
                refresh(s)
                return {'FINISHED'}
            if op=='split_vector':
                if not can_split(self.value):return {'CANCELLED'}
                if self.value=='location' and spatial.MODE in o:spatial.separate(o)
                else:split_vector(o,self.value)
                refresh(s)
                return {'FINISHED'}
            if op in ('property','insert','T'):
                t+=s.frame_subframe
                path='color' if op=='T' else self.value
                if path not in [v[0] for v in props(o)]:raise ValueError('属性不支持')
                i=3 if path=='color' else self.delta
                if fx.blocked(o,path,i):raise ValueError('请先解除该通道的表达式')
                if path=='color':opacity(o)
                refit=value_refit(o,path,t) if op=='property' else None
                if op=='property' and scale_linked(o,path):
                    setattr(o,path,proportional_scale(tuple(getattr(o,path)),i,self.x))
                    if not any(c.data_path==path for c in animated(o)):return {'FINISHED'}
                    i=-1
                elif op=='property':
                    getattr(o,path)[i]=self.x
                    linked=self.grouped and path!='color' and not fx.blocked(o,path,-1)
                    tracks=[c for c in animated(o) if c.data_path==path and (linked or c.array_index==i)]
                    if not tracks:return {'FINISHED'}
                    if linked:
                        existing={c.array_index for c in tracks if any(abs(k.co.x-t)<.0001 for k in c.keyframe_points)}
                        for axis in range(len(getattr(o,path))):
                            if axis!=i and axis not in existing and not defaults.insert_key(o,path,axis,t):
                                raise ValueError('插帧失败')
                if not defaults.insert_key(o,path,i,t):raise ValueError('插帧失败')
                if refit:refit()
            elif op in ('P','R','S'):
                t+=s.frame_subframe
                path=PROP[op]
                if op=='R' and o.rotation_mode in ('QUATERNION','AXIS_ANGLE'):path='rotation_'+o.rotation_mode.lower()
                if fx.blocked(o,path,-1):raise ValueError('请在未绑定的维度上打帧')
                if not defaults.insert_key(o,path,-1,t):raise ValueError('插帧失败')
            elif op=='batch':
                if not clip:raise ValueError('请先复制缓动')
                targets=batch_targets(ctx,animated(o)[self.idx],self.key,self.grouped)
                for fc in targets:
                    shape(fc.keyframe_points[self.key],fc.keyframe_points[self.key+1],clip)
                    fc.update()
                self.report({'INFO'},'已应用缓动：%d 个通道'%len(targets))
            elif op=='parent':
                p=s.objects.get(self.value)
                if self.value and not p:raise ValueError('未找到父级')
                bind_parent(ctx,o,p)
                return {'FINISHED'}
            elif op in ('left','right','move','stagger'):
                keys_only=False
                if op=='stagger':
                    payload=json.loads(self.value) if self.value else {}
                    if not isinstance(payload,dict):payload={}
                    if isinstance(payload,dict) and payload.get('names'):
                        group=[s.objects.get(n) for n in dict.fromkeys(payload['names'])]
                        keys_only=bool(payload.get('keys_only'))
                    else:
                        selected_set=set(ctx.selected_objects)
                        group=[ob for ob in motion.layer_order(ctx.view_layer.objects) if ob in selected_set]
                    if not group or None in group:raise ValueError('图层已变更，请重新选择')
                    if len(group)<2:raise ValueError('请在时间轴或视口多选至少 2 个图层')
                else:
                    group=[o]
                    payload={}
                    if self.value:
                        data=json.loads(self.value)
                        if isinstance(data,dict):payload,data=data,data['names']
                        group=[s.objects.get(n) for n in dict.fromkeys(data)]
                        if not group or None in group:raise ValueError('图层已变更，请重新选择')
                tasks=[]
                modes,kept=motion.mobility(group,s,op,keys_only)
                for i,obj in enumerate(group):
                    if obj.name not in modes:continue
                    a,b=span(obj,s)
                    d=self.delta*(i if op=='stagger' else 1)
                    if payload.get('offsets'):
                        d=payload['offsets'][i]
                        if not d:continue
                    elif self.grouped and op in ('left','right'):
                        d=t-(a if op=='left' else b)
                    if op=='left':a+=d
                    elif op=='right':b+=d
                    else:a+=d;b+=d
                    if not keys_only and not -1048573<=a<=b<=1048573:raise ValueError('出入点无效')
                    if op in ('move','stagger'):
                        for c in object_curves(obj):
                            times=[motion.f32(k.co.x+d) for k in c.keyframe_points]
                            if any(y-x<.01 for x,y in zip(times,times[1:])):
                                raise ValueError('不能跨越相邻关键帧')
                    tasks.append((obj,a,b,d))
                if not modes:raise ValueError(next(iter(kept.values())))
                if op in ('move','stagger'):
                    done=set()
                    data,reasons=motion.carried({obj:d for obj,_,_,d in tasks},s)
                    kept|=reasons
                    for obj,a,b,d in tasks:
                        ad=obj.animation_data
                        slot=ad and ad.action and ad.action_slot and (ad.action.session_uid,ad.action_slot.handle)
                        # Layers on one action move it once.
                        if slot and slot not in done:
                            done.add(slot)
                            for c in [c for c in curves(obj) if len(c.keyframe_points)] if modes[obj.name] in ('all','own') else object_curves(obj):
                                shift(c,range(len(c.keyframe_points)),d)
                        for tag in obj.pm_tags:tag.frame+=d
                        if modes[obj.name]=='all' and obj.pm_span:
                            obj.pm_in+=d
                            obj.pm_out+=d
                    for owner,rows,d in data.values():
                        for c in rows:shift(c,range(len(c.keyframe_points)),d)
                        owner.update_tag()
                    # A folder's own markers follow when all of it moves by the same amount.
                    moved={obj.session_uid:d for obj,_,_,d in tasks}
                    for col in s.collection.children_recursive:
                        if not len(col.pm_tags) or not tag_open(col):continue
                        steps={moved.get(ob.session_uid) for ob in col.all_objects if not ob.pm_lock and ob.name not in kept}
                        if len(steps)==1 and None not in steps:
                            for tag in col.pm_tags:tag.frame+=next(iter(steps))
                for obj,a,b,d in tasks:
                    if modes[obj.name] in ('span','own'):
                        start,end=motion.source_span(obj,s,*span(obj,s))
                        if op in ('move','stagger'):start+=d;end+=d
                        (setspan if modes[obj.name]=='span' else setclip)(obj,a,b)
                        obj[motion.SOURCE]=(min(start,a),max(end,b))
                if kept and runner:runner.say(f'{len(kept)} 个图层没有完全跟着动 · '+language.native(next(iter(kept.values()))))
            else:
                c=animated(o)[self.idx]
                if op not in ('copy','copyval'):check_channel(c)
                keys=c.keyframe_points
                p=keys[self.key]
                if self.grouped and op in GROUPED_EASE:
                    # Only change intervals with the same two endpoints. Keep
                    # older, staggered tracks intact when rejoining dimensions.
                    start,end=p.co.x,keys[self.key+1].co.x
                    if op=='paste' and not clip:raise ValueError('请复制缓动')
                    changed=False
                    for fc in animated(o):
                        if fc.data_path!=c.data_path:continue
                        pair=fc.keyframe_points
                        j=next((i for i in range(len(pair)-1) if pair[i].co.x==start and pair[i+1].co.x==end),None)
                        if j is None:continue
                        if op in ('late_peak','reverse') and abs(pair[j].co.y-pair[j+1].co.y)<1e-7:continue
                        changed=True
                        if op=='hold':pair[j].interpolation='CONSTANT'
                        elif op=='linear':pair[j].interpolation='LINEAR'
                        elif op in ('late_peak','bounce','elastic'):motion_preset(pair[j],pair[j+1],op)
                        elif op=='reverse':
                            mode,a,b,r,d=copyshape(pair[j],pair[j+1])
                            shape(pair[j],pair[j+1],(mode,r,d,a,b))
                        else:shape(pair[j],pair[j+1],clip if op=='paste' else ('BEZIER',self.x,0,self.y,0))
                        fc.update()
                    if not changed:raise ValueError('此段起止值相同，无法生成单向运动')
                elif op in ('f9','fin','fout'):
                    indices=[int(n) for n in self.value.split(',') if n]
                    if not indices:raise ValueError('请选择关键帧')
                    times={keys[j].co.x for j in indices}
                    group=[fc for fc in animated(o) if fc.data_path==c.data_path] if self.grouped else [c]
                    for c in group:
                        keys=c.keyframe_points
                        indices=[j for j,p in enumerate(keys) if p.co.x in times]
                        apply_ease(keys,indices,op)
                        c.update()
                elif op=='key':
                    group=[fc for fc in animated(o) if fc.data_path==c.data_path] if self.grouped else [c]
                    tasks=[]
                    for fc in group:
                        check_channel(fc)
                        indices=[j for j,k in enumerate(fc.keyframe_points) if k.co.x==p.co.x]
                        dest=[k.co.x+(self.delta if j in indices else 0) for j,k in enumerate(fc.keyframe_points)]
                        if any(y-x<.01 for x,y in zip(dest,dest[1:])):raise ValueError('不能跨越相邻关键帧')
                        if indices:tasks.append((fc,indices))
                    for fc,indices in tasks:shift(fc,indices,self.delta)
                else:
                    q=keys[self.key+1]
                    if op=='copyval':
                        values=p.co.y,q.co.y
                        return {'FINISHED'}
                    if op=='pasteval':
                        if values is None:raise ValueError('请先复制数值')
                        data=copyshape(p,q) if p.interpolation=='BEZIER' and abs(p.co.y-q.co.y)>1e-7 else None
                        fits=strays_at(c)
                        p.co_ui.y,q.co_ui.y=values
                        if data:shape(p,q,data)
                        c.update()
                        settle_at(c,fits)
                        refresh(s)
                        return {'FINISHED'}
                    if op=='reverse':
                        mode,a,b,r,d=copyshape(p,q)
                        shape(p,q,(mode,r,d,a,b))
                        c.update()
                        refresh(s)
                        return {'FINISHED'}
                    if op=='copy':
                        clip=copyshape(p,q)
                        return {'FINISHED'}
                    if op=='late_peak':
                        if abs(q.co.y-p.co.y)<1e-8:raise ValueError('此段起止值相同，无法生成单向运动')
                        motion_preset(p,q,op)
                    elif op=='paste':
                        if not clip:raise ValueError('请复制缓动')
                        shape(p,q,clip)
                    elif op in HANDLES:set_handle(p,q,op,self.x,self.y)
                    elif op in ('bounce','elastic'):motion_preset(p,q,op)
                    elif op=='hold':p.interpolation='CONSTANT'
                    elif op=='linear':p.interpolation='LINEAR'
                    elif op=='ease':shape(p,q,('BEZIER',self.x,0,self.y,0))
                    else:raise ValueError('未知操作')
                    c.update()
            refresh(s)
            return {'FINISHED'}
        except (ValueError,IndexError,RuntimeError,TypeError,AttributeError,ReferenceError) as e:
            self.report({'WARNING'},str(e))
            return {'CANCELLED'}

class PM_Dialog(bpy.types.Operator):
    bl_idname='pm.dialog'
    bl_label='PotatoKey'
    bl_options={'UNDO'}
    cmd:StringProperty()
    name_id:StringProperty()
    value:StringProperty(name='名称')
    step:IntProperty(name='间隔帧数',default=3,min=-999,max=999)
    reverse:BoolProperty(name='倒序',default=False,options={'SKIP_SAVE'})
    keys_only:BoolProperty(name='仅错开关键帧（不动出入点）',default=False,options={'SKIP_SAVE'})
    def invoke(self,ctx,event):
        if self.cmd=='number':
            obj=ctx.scene.objects.get(self.name_id)
            if not runner or not obj or not any(a==('value',self.name_id,self.value,self.channel) for *_,a in runner.hit):
                return {'CANCELLED'}
            runner.obj=obj.name
            runner.number_edit=NumberField(obj,self.value,self.channel,ctx.scene.frame_current_final)
            runner.area.tag_redraw()
            return {'FINISHED'}
        if self.cmd=='rename':
            return ctx.window_manager.invoke_props_dialog(self,width=260,title=language.native('重命名图层'),confirm_text=language.native('确定'))
        if self.cmd=='parent':
            ob=ctx.scene.objects.get(self.name_id)
            self.value=ob.parent.name if ob and ob.parent else ''
        return ctx.window_manager.invoke_props_dialog(self)
    number:FloatProperty(name='数值',precision=4)
    channel:IntProperty()
    def draw(self,ctx):
        if self.cmd=='rename':
            self.layout.activate_init=True
            self.layout.prop(self,'value',text='')
        elif self.cmd=='parent':self.layout.prop_search(self,'value',ctx.scene,'objects',text=language.native('父级'))
        else:
            self.layout.label(text=language.native('按时间轴图层顺序依次偏移选中图层'))
            self.layout.prop(self,'step',text=language.native('间隔帧数'))
            self.layout.prop(self,'reverse',text=language.native('倒序'))
            self.layout.prop(self,'keys_only',text=language.native('仅错开关键帧（不动出入点）'))
    def execute(self,ctx):
        if self.cmd=='number':
            return bpy.ops.pm.edit(cmd='property',name_id=self.name_id,value=self.value,delta=self.channel,x=self.number/factor(self.value,self.channel),
                                   grouped=bool(runner and (self.name_id,self.value) not in runner.axes))
        if self.cmd=='parent' and runner:
            return bpy.ops.pm.edit(cmd='layers_parent',name_id=self.name_id,value=json.dumps([runner.targets(ctx,self.name_id,True),self.value]))
        if self.cmd=='stagger':
            ordered=list(motion.layer_order(ctx.view_layer.objects))
            chosen=[ob.name for ob in ordered if runner and ob.name in runner.layers]
            if len(chosen)<2:
                selected_set=set(ctx.selected_objects)
                chosen=[ob.name for ob in ordered if ob in selected_set]
            if self.reverse:chosen.reverse()
            return bpy.ops.pm.edit(cmd='stagger',name_id=self.name_id,value=json.dumps({'names':chosen,'keys_only':bool(self.keys_only)}),delta=self.step)
        return bpy.ops.pm.edit(cmd=self.cmd,name_id=self.name_id,value=self.value,delta=self.step)


def tag_color():
    return FloatVectorProperty(name='颜色',subtype='COLOR_GAMMA',size=3,min=0,max=1,
                               default=(1.,.73,.22),options=set())

class PM_LayerTag(bpy.types.PropertyGroup):
    frame:IntProperty(options=set())
    color:tag_color()

def tag_at(obj,frame):
    return next((t for t in obj.pm_tags if t.frame==frame),None)

def tag_owner(scene,name):
    """Markers sit on layers and on folders. A folder goes by its number, never by a layer's name."""
    from . import folders
    if name.startswith(folders.NAME):
        uid=int(name[len(folders.NAME):])
        return next((c for c in scene.collection.children_recursive if c.session_uid==uid),None)
    return scene.objects.get(name)

def tag_open(owner):
    return bool(owner and owner.is_editable and not owner.library and not getattr(owner,'pm_lock',False))

def slider_names(obj):
    for name in obj.keys():
        if not name.startswith('滑块') or type(obj.get(name)) is not float:continue
        info=obj.id_properties_ui(name).as_dict()
        if info.get('description') in {brand+' · effect("'+name+'")' for brand in ('PotatoKey','Potato Motion')}:yield name

def remove_slider(obj,name):
    if not obj or obj.pm_lock or obj.library or not obj.is_editable or name not in slider_names(obj):
        raise ValueError('控制器不可编辑')
    path='["'+bpy.utils.escape_identifier(name)+'"]'
    ad=obj.animation_data
    if (ad and (ad.nla_tracks or any(c.data_path==path for c in ad.drivers))) or any(
            c.data_path==path for c in curves(obj)):
        raise ValueError('请先解除控制器动画或驱动')
    # A driver may live on a different object, material or node tree.
    for owner in {obj} | bpy.data.user_map(subset=[obj]).get(obj,set()):
        data=getattr(owner,'animation_data',None)
        if data and any(t.id==obj and t.data_path==path for c in data.drivers
                        for v in c.driver.variables for t in v.targets):
            raise ValueError('控制器仍被引用，请先解除绑定')
    del obj[name]
    obj.update_tag()

class PM_PT_marker_name(bpy.types.Panel):
    """The name of the scene marker that is picked. Blender's own text field, so that Chinese can be typed."""
    bl_idname='PM_PT_marker_name'
    bl_label='标记名称'
    bl_space_type='DOPESHEET_EDITOR'
    bl_region_type='HEADER'
    bl_ui_units_x=10
    def draw(self,ctx):
        marker=runner and runner.scene_marker(ctx.scene)
        if not marker:return
        # Only the field: a click on anything else closes the popup.
        self.layout.activate_init=True
        self.layout.prop(marker,'name',text='')

class PM_OT_layer_tag(bpy.types.Operator):
    bl_idname='pm.layer_tag'
    bl_label='图层标记'
    bl_options={'UNDO','INTERNAL'}
    targets:StringProperty(options={'SKIP_SAVE'})
    frame:IntProperty(options={'SKIP_SAVE'})
    title:StringProperty(name='名称',maxlen=80,options={'SKIP_SAVE'})
    color:tag_color()
    action:StringProperty(options={'SKIP_SAVE'})

    def invoke(self,ctx,event):
        names=json.loads(self.targets)
        if self.action=='remove':return self.execute(ctx)
        prior=tag_at(tag_owner(ctx.scene,names[0]),self.frame)
        if prior:
            self.title,self.color=prior.name,prior.color
        else:
            self.title=language.native('标记')+' '+str(self.frame)
            self.properties.property_unset('color')
        return ctx.window_manager.invoke_props_dialog(self,width=290,
            title=language.native('编辑标记' if prior else '添加标记'),confirm_text=language.native('确定'))

    def draw(self,ctx):
        layout=self.layout
        from . import folders
        names=json.loads(self.targets)
        group=names[0].startswith(folders.NAME)
        label=f'第 {self.frame} 帧    ·    {len(names)} 个'+('分组' if group else '图层')
        if language.current(ctx)=='EN':label=f'Frame {self.frame}    ·    {len(names)} '+('groups' if group else 'layers')
        layout.label(text=language.native(label))
        field=layout.row()
        field.activate_init=True
        field.prop(self,'title',text=language.native('名称'))
        layout.prop(self,'color',text=language.native('颜色'))

    def execute(self,ctx):
        objects=[tag_owner(ctx.scene,n) for n in json.loads(self.targets)]
        if not objects or not all(map(tag_open,objects)):
            self.report({'WARNING'},'图层已变更或不可编辑')
            return {'CANCELLED'}
        if any((tag_at(ob,self.frame) is None)!=(self.action=='add') for ob in objects):
            self.report({'WARNING'},'标记已改变，请重新选择')
            return {'CANCELLED'}
        for ob in objects:
            if self.action=='remove':
                ob.pm_tags.remove(next(i for i,t in enumerate(ob.pm_tags) if t.frame==self.frame))
            else:
                tag=ob.pm_tags.add() if self.action=='add' else tag_at(ob,self.frame)
                tag.frame=self.frame
                tag.name=self.title.strip() or language.native('标记')+' '+str(self.frame)
                tag.color=self.color
        if runner:runner.area.tag_redraw()
        return {'FINISHED'}

from . import defaults,native_text,timeline_media

def core_register():
    for cls in (timeline_media.PM_Follow,defaults.PM_Dash,defaults.PM_Tint,PM_LayerTag,PM_PT_marker_name,PM_OT_layer_tag,PM_Edit,PM_Dialog):bpy.utils.register_class(cls)
    native_text.register()
    bpy.types.Object.pm_tags=CollectionProperty(type=PM_LayerTag,options=set())
    bpy.types.Collection.pm_tags=CollectionProperty(type=PM_LayerTag,options=set())
    for name in SCALE_LINKS.values():
        setattr(bpy.types.Object,name,BoolProperty(name='等比缩放',default=True,options=set()))
    bpy.types.Object.pm_label=IntProperty(name='颜色标签',default=0,min=0,max=len(LABELS),options=set())
    for name in ('pm_lock','pm_shy','pm_span','pm_in','pm_out'):
        setattr(bpy.types.Object,name,BoolProperty() if name in ('pm_lock','pm_shy','pm_span') else IntProperty())


BG='202124'
SIDE='242528'
FG='dedfe8'
DIM='a0a3b3'
ORANGE='ffc080'
palette={}
def fade(col,alpha):
    return (*rgb(col)[:3],alpha)

_veil=1.
@contextlib.contextmanager
def veil(alpha):
    """Everything drawn inside is that much see-through."""
    global _veil
    _veil=alpha
    try:yield
    finally:_veil=1.

def rgb(col):
    if not isinstance(col,tuple):col=palette[col] if col in palette else tuple(v/255 for v in bytes.fromhex(col))+(1.,)
    return col if _veil==1 else (*col[:3],col[3]*_veil)

def ui_scale(ctx):
    return max(.75,ctx.preferences.system.ui_scale*ctx.preferences.ui_styles[0].widget.points/11)

def theme(ctx,graph=False):
    t=ctx.preferences.themes[0]
    sp=(t.graph_editor if graph else t.dopesheet_editor).space
    ui=t.user_interface
    w=ui.wcol_regular
    def color(v):return tuple(v[:3])+(1.,)
    def mix(a,b,k):return tuple((1-k)*x+k*y for x,y in zip(color(a),color(b)))
    def lifted(widget):
        # widget_active_color in interface_widgets.cc, the look of a button under the pointer.
        h,l,sat=colorsys.rgb_to_hls(*widget.inner[:3])
        return (*colorsys.hls_to_rgb(h,min(1.,l*(1.2 if sum(widget.text[:3])>sum(widget.inner[:3]) else 1.1)),min(1.,sat*1.15)),1.)
    def contrast(surface,ink):
        def luminance(rgb):
            return sum(k*(v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)
                       for v,k in zip(rgb,(.2126,.7152,.0722)))
        bg=luminance(surface)
        end=(0.,)*3 if bg>.179 else (1.,)*3
        for i in range(11):
            candidate=mix(ink,end,i/10)
            fg=luminance(candidate)
            if (max(bg,fg)+.05)/(min(bg,fg)+.05)>=4.5:return candidate
        return color(end)
    ruler=t.regions.scrubbing.back
    bg=sp.back
    fg=w.text
    accent=w.inner_sel
    anim=t.common.anim
    menu,item=ui.wcol_menu_back,ui.wcol_menu_item
    tip=ui.wcol_tooltip
    text=t.text_editor
    # Menu hover in Blender is a neutral lift on the popup background.
    # Derive it from the actual surface and ink so light themes invert too.
    palette.update({
        'menu_bg':color(menu.inner),'menu_edge':color(menu.outline),
        'menu_hover':mix(menu.inner,item.text,.20),'menu_text':color(item.text),
        'menu_active':color(item.text_sel),'menu_muted':color(menu.text),
        'menu_dim':mix(menu.inner,item.text,.47),'menu_rule':mix(menu.inner,item.text,.12),
        'menu_button':color(ui.wcol_menu.inner),'menu_choice':color(item.inner_sel),
        'floating':color(tip.inner),'tip_text':color(tip.text),'tip_edge':color(tip.outline),
        'code_bg':color(text.space.back),'code_ink':color(text.space.text_hi),
        'code_gutter':color(text.line_numbers_background),'code_line':color(text.line_numbers),
        'code_selected':color(text.selected_text),'code_cursor':color(text.cursor),
        'code_num':color(text.syntax_numbers),'code_string':color(text.syntax_string),
        'code_symbol':color(text.syntax_symbols),'driven':mix(ui.wcol_state.inner_driven,fg,.55),
        # Sidebar, search and snapshots look like Blender's own popovers:
        # the dark popup, the greyer wells of its menus on it, and light tool buttons.
        **{k:mix(menu.inner,ui.panel_text,v) for k,v in dict(side_panel=0,side_line=.13,side_rule=.12,side_muted=.60,
            win_bg=0,win_edge=.13,win_rule=.12,win_muted=.60,win_head=.05).items()},
        **{k:mix(ui.wcol_tool.inner,ui.wcol_tool.text,v) for k,v in dict(side_button=0,side_hover=.12,win_button=0,win_hover=.12,win_lift=0).items()},
        'side_well':color(ui.wcol_menu.inner),'side_text':color(ui.panel_text),
        'tab':color(ui.wcol_tab.inner),'tab_on':color(ui.wcol_tab.inner_sel),'tab_hover':lifted(ui.wcol_tab),
        'tab_edge':color(ui.wcol_tab.outline),'tab_edge_on':color(ui.wcol_tab.outline_sel),
        'tab_text':color(ui.wcol_tab.text),'tab_text_on':color(ui.wcol_tab.text_sel),
        'find':color(ui.wcol_text.inner_sel),'find_edge':color(ui.wcol_text.outline_sel),'caret':color(ui.widget_text_cursor),
        'win_well':color(ui.wcol_menu.inner),'win_choice':color(ui.wcol_tool.inner_sel),
        'win_text':color(ui.panel_text),'win_active':color(ui.wcol_tool.text_sel),
        'win_link':tuple(min(1.,v*1.45) for v in ui.wcol_tool.inner_sel[:3])+(1.,) if sum(menu.inner[:3])<1.5 else color(ui.wcol_tool.inner_sel),
        'win_guide':mix(ui.wcol_tool.inner_sel,ui.wcol_tool.text,.38),
        **{'tag_'+k:color(t.strip_color[i].color) for k,i in zip('abcd',(4,0,3,1))},
        'warning':mix(ui.wcol_state.error,fg,.40),
        'axis_x':color(ui.axis_x),'axis_y':color(ui.axis_y),'axis_z':color(ui.axis_z),
        'axis_w':color(ui.axis_w),'curve':color(anim.keyframe),
        'combined_curve':(.82,.48,1.,1.) if sum(bg[:3])<1.5 else (.48,.18,.66,1.),
        'graph_vertex':color(t.graph_editor.vertex),'graph_selected':color(t.graph_editor.vertex_select),
        'graph_active':color(t.graph_editor.vertex_active),'handle_vertex':color(t.common.curves.handle_vertex),
        'handle_selected':color(t.common.curves.handle_vertex_select),
        'light_icon':color(ui.icon_scene),'camera_icon':color(ui.icon_object_data),
        'empty_icon':color(ui.icon_collection),'object_icon':color(ui.icon_object),
        BG:color(bg),SIDE:color(ruler),FG:color(fg),DIM:mix(ruler,fg,.85),
        ORANGE:color(t.regions.scrubbing.time_marker_selected),
        'ruler':color(ruler),'grid':color(t.graph_editor.grid if graph else t.dopesheet_editor.grid),
        'timeline_key':color(anim.keyframe),'timeline_hover':color(sp.text_hi),
        'timeline_selected':color(anim.keyframe_selected),
        'layer_row':color(sp.header),'layer_text':color(fg),
        'switch_well':color(ui.wcol_text.inner),'field':color(ui.wcol_menu.inner),
        'search_text':contrast(ui.wcol_text.inner,ui.wcol_text.text),
        'field_text':contrast(ui.wcol_menu.inner,ui.wcol_menu.text),
        'layer_selected':mix(sp.header,accent,.30),'name_focus':mix(sp.header,accent,.72),'name_ink':color(w.text_sel),
        'value_ink':color(ui.wcol_num.text),'minor':mix(bg,ruler,.45),'outside':mix(bg,ruler,.8),
        'number_ink':contrast(ruler,mix(ui.axis_z,ui.widget_text_cursor,.25) if sum(ruler[:3])<1.5 else mix(anim.playhead,ui.wcol_num.text,.35)),
        'layer':color(anim.channels),'property_focus':color(anim.channels_sub),
        'strip':mix(bg,anim.channels,.48),'strip_active':mix(anim.channels,accent,.74),
        'key':color(anim.keyframe),'gold':color(anim.keyframe_selected),
        'edge':color(t.dopesheet_editor.keyframe_border),'label':color(sp.text),
        'lineband':mix(bg,ruler,.27),'row':mix(ruler,bg,.34),'seam':color(w.outline),'rail':mix(bg,ruler,.32),
        'graphgrid':color(t.graph_editor.grid),'muted':mix(ruler,fg,.65),'well':color(ui.wcol_text.inner),
        'cursor':color(anim.playhead),'hotrow':mix(ruler,fg,.115),'head':color(anim.playhead),'workbar':color(ui.wcol_num.inner),
        'property':color(fg),'guide':color(ui.widget_text_cursor),'highlight':color(w.text_sel),
        'focus':color(accent),'hover':mix(bg,fg,.12),'tick':mix(ruler,fg,.57)})
    # The eye is painted directly on the row, including the selected row.
    for surface in ('layer_row','layer_selected','hotrow'):
        palette['eye_'+surface]=contrast(palette[surface],fg)
    for name in AXIS_INK.values():
        palette['text_'+name]=contrast(ruler,palette[name])
    palette['graph_wire'],palette['graph_wire_sel']=color(t.common.curves.handle_free),color(t.common.curves.handle_sel_free)
    if graph:
        curves=t.common.curves
        for kind,field in (('FREE','free'),('VECTOR','vect'),('ALIGNED','align'),
                           ('AUTO','auto'),('AUTO_CLAMPED','auto_clamped')):
            palette['wire_'+kind]=color(getattr(curves,'handle_'+field))
            palette['wire_sel_'+kind]=color(getattr(curves,'handle_sel_'+field))
    return ui_scale(ctx)


# A single cached unit quad covers small UI fills. Distances are measured
# in physical pixels, including a one-pixel coverage ramp on both edges.
def ui_shape_batch():
    info=gpu.types.GPUShaderCreateInfo()
    iface=gpu.types.GPUStageInterfaceInfo('pm_outline')
    iface.smooth('VEC2','localPos')
    info.vertex_in(0,'VEC2','corner')
    info.vertex_out(iface)
    info.fragment_out(0,'VEC4','outColor')
    for ty,key in [('MAT4','mvp'),('VEC4','rect'),('VEC4','fillCol'),('VEC4','edgeCol'),('VEC4','style')]:
        info.push_constant(ty,key)
    info.vertex_source("""
        void main() {
            localPos=corner*(rect.zw+vec2(1.5));
            gl_Position=mvp*vec4(rect.xy+localPos,0.0,1.0);
        }
    """)
    info.fragment_source("""
        void main() {
            vec2 p=abs(localPos);
            vec2 halfSize=rect.zw;
            if(style.z< -3.5) {
                // One physical pixel, alternating on/off every four pixels.
                vec2 edge=halfSize-p;
                if(min(edge.x,edge.y)<0.0) discard;
                float pos=(edge.x<edge.y)?localPos.y+halfSize.y:localPos.x+halfSize.x;
                outColor=min(edge.x,edge.y)<1.0 && mod(pos,8.0)<4.0 ? edgeCol : fillCol;
                return;
            }
            if(style.z< -2.5) {
                // Filled submenu arrow with a one-pixel anti-aliased edge.
                float d=max(-localPos.x-rect.z,(localPos.x+2.0*p.y-rect.z)*0.447214);
                outColor=vec4(fillCol.rgb,fillCol.a*clamp(0.5-d,0.0,1.0));
                return;
            }
            if(style.z< -1.5) {
                // Three equal switch wells in a single draw per layer.
                float pitch=rect.z-rect.w;
                p.x=min(p.x,abs(p.x-pitch));
                halfSize.x=rect.w;
            }
            float radius=style.x;
            if(style.z==0.0 && style.w>0.5) {
                if(style.w>2.5 || (localPos.x<0.0 ? style.w<1.5 : style.w>1.5)) radius=0.0;
            }
            vec2 q=p-halfSize+radius;
            float d=length(max(q,vec2(0.0)))+min(max(q.x,q.y),0.0)-radius;
            if(style.z>0.5) {
                // Key glyphs use a single coverage pass, without a stroke.
                vec4 keyColor=fillCol;
                if(style.z>2.5) {
                    d=length(p)-rect.z;
                    if(style.w>0.5) {
                        float side=(style.w<1.5)?localPos.x:-localPos.x;
                        keyColor.a*=mix(1.0,0.5,smoothstep(-0.5,0.5,side));
                    }
                } else {
                    float t=clamp((p.y/rect.w-0.10)/0.68,0.0,1.0);
                    float waist=rect.z*(0.28+0.72*t*t*(3.0-2.0*t));
                    float slope=6.0*t*(1.0-t)*(0.72/0.68);
                    float norm=inversesqrt(1.0+slope*slope);
                    float x=localPos.x;
                    float a=style.z>1.5?(-x-waist)*norm:(p.y-x-rect.z)*0.707107;
                    float b=style.w>1.5?( x-waist)*norm:(p.y+x-rect.z)*0.707107;
                    d=max(p.y-rect.w,max(a,b));
                }
                outColor=vec4(keyColor.rgb,keyColor.a*(1.0-smoothstep(-0.78,0.78,d)));
                return;
            }
            vec4 ink=mix(fillCol,edgeCol,smoothstep(-0.7,0.7,d+style.y));
            outColor=vec4(ink.rgb,ink.a*(1.0-smoothstep(-0.72,0.72,d)));
        }
    """)
    shader=gpu.shader.create_from_info(info)
    quad=batch_for_shader(shader,'TRI_FAN',{'corner':[(-1,-1),(1,-1),(1,1),(-1,1)]})
    return shader,quad


# Blender UI icons (Blender Authors, GPL-2.0-or-later).
# https://github.com/blender/blender/tree/main/release/datafiles/icons_svg
# hide_off, hide_on, unlocked, locked. 4x alpha atlas for the GPU canvas.
# Opacity and tint follow the theme at draw time. No external dependencies.
_ICON_ATLAS=(
    b"eNrtW29sVFUWv/e+x7SlttOpJba6NGJjqvyJbnYTwRqkJibqB6UiwRiV8FExSIGo2UXW3Q0bKWZhpX2vf5gpM69gsolrApj4"
    b"wWgFI1H8g0bwAw1i1g+bTpmZ1g92Zt57d8+d+6adzry/MwxTm56QMnPfO6/3d86553fuua8ILcqiLMo8Eewo5dWvsJASbyHX"
    b"5VdUUHyBhoCNNAR85dWvsPe7Lk/EbGXicpe1B0vVr/jar/6ZOsp/q63WsDv9n6vnaw7AqDGuabrd5HVNizcibKtvK3b6lccf"
    b"uEZ1PRGLm8duPJbQdXotYI2f6dt7305/HuCPURq/3Tp93R6nNGaHP+aMP+YBf8mM6Umd44/VWd9RF/OIn4V8kfixIAr8E3wo"
    b"wgaYEJz/yRX+RkzmFCszXwhujN0g/2OBY6/x+2s4tXgzAeaIxaV+/1IxZ8AN/pz5YX8g4MfW153wQy6BnOEdPwPf/PibJ7+9"
    b"Go1e/fZUz8YWY9BDGbds3bO79x96++1D/9jz3LplbgqvfHwYNfwYi/3YMPvdG349k0sgZ+je8IOrhI3/juWaLf5ul+i6dITb"
    b"fGt3ShElHBwaHBwKhpWI1H2/z1G/EH9gitKpQPH4WS6pi3nED37e+hXcqk5Pp5lKenpahf++2YbdhQBBZMN+JTzY1ysNDB09"
    b"OjQg9fYNhpX9nYKDAUzwX9P1a6Xgb8QsZ3jBD85fdwbApzPYU5OTqYwN0mCCsx2wjJ2DGLW/roSkvoFjyrH+wz09h2X4MNAn"
    b"hUb2tSPbX22C3/a7C/wBZDaG7ZyP96WpqmmUah+/2nlnU9Odna9+zL5pKlXfIE4hAM5/MnhMkoaUwdc2rmmpraqqbV7zxGuD"
    b"ypAkDQefInYhMA/wC+iWD6gOSKkevGd2+N6gDkOqTj9otjcAQQ17jvdL/cqRp1tzx1ufPqLA8PFXGmwMUPn4F9GqyzTNsH7/"
    b"ADxPFICJiSDC/Q98z2ySpmOrkWgH/7YDEUkKhrY1cdrnvM24r2lbKCRJkZ7l1gaseP4TUUeUwrpP09P1SMxxFBFR/Wl+ZaLD"
    b"2gAEtR0ZluRIz5pMHplTDyC0+kBEloZ72ywjoNL8B/Anwcvw77SQ7yUYeJ9fm7Q0AMDvC0nySHc9Kqx2wAJ1O0dkOSjfZWWA"
    b"Ctc/Alqbga/RSzfN5PmZ8p3gm36AS8wAa81DmKAVfUGA/6wF0cPgM4osBeU7LAxQ2fpXQCvHGUBdU7MAMVv5mR/cPCrbnGt0"
    b"fKWZAQhq+VdI7h/pQtb9CdQ10i8Hj9xqboCK7n9g+leY92GJDxsBziZZXz9TuYpomKUAuOlKSyEAjOrfHJZlpQvZVPrQoFJk"
    b"efhAg+kUKrn/xaT2iwx8qifvxgJ/XPXLn46Pn325misIeGUq83SVflGbDxJj358iEPxPOfVnN43IUvj1KrMYqWD/AxC/l3Eu"
    b"gBvlEAhafp7rnF+eHRnlJkrT/yAR5wF7YUSSRrYi+30e5JXn2X3bzcx0nfpf2bjPFzt9ER3i8OHnHixmZlrzNU2quq4m6dc1"
    b"GVQifsW4KUX/OZcECNoMflV2OG5z4YaXFDDAFhMDGP3LgjXrtn9ZfP9TQN0GMkhv6zPZTUQ7aIoaaHdk0ApoA0uQ3ErduTkQ"
    b"o4cgs4f3uWitYly1NyzJysMmXoD0MDYR1zO8FS+u/22lH8/woB6fGDPRF9BmVvXx9ZHiBQrGn2sqB6tqn2dwAb+njPUFleDm"
    b"WQMQ9PtjA1LoLVedJahqDoak/vAfTXFUZXKcZQ50PL+w1jfGq0zj5iddy+aHRBNDAek8ms0lOo3W87GmRHZM06/m5DDy11Dv"
    b"UanVXYMAEot0tDf0d2JeI9Q5cKDT+ZeVfnacuMTvz8E/bo8f470nQqHV7vsjq4LDJ/5sulaMGie3BvJ0fmmlPztuWvqYxf95"
    b"1/GP0Yp9+//g/lyJoHv/tneFTQ0QK7pHb6Vv/1zT/NdNk3woCcmO578HZ/PfzrwaEHuZMfY8//LiB3iHZ/hvl8F/Sy/QJJwm"
    b"aUl6YakT/2GP58rEygbXAX/cGn/c6rm59c9H2Wqn9Uvu7C9bC+qf95CAy3gGVAp+/zilk8sK8S+bpHTcb1k7kdrzRv2bMupf"
    b"gmp2nYtGz+2q4fAFfLd1/Tt/8PvGoIHVnh+OBN0F7asxn+VzCbo1u/8J5ex//P6c/U/IZv8zT/DDxD6BhLUJ5/UoRLwJhj+x"
    b"mTfsf6PG/vc+8/3vfbb737Ljd3eWKKK39F9puLB/E6G/6gftmnewwU/w/sdF8/7HRd7/SKwtH/zS/c9IStWnbptL9AT/7hdo"
    b"626wnTn0vxK8x3WKFNqPnOLXEh12Riwf/rm9MJsnLLmoJ+kJtATnjqF3aFK/tAQ7xE7HBO9ynqzL73/WnXTuf5YRP++FXmlw"
    b"jgsRbaVwWvNiDgCY/otwokOfd5q6iNaM8f73d+uYmtH/hgd1fMf735dXlxW+Xf0CvfBfXLy7AhM+R9Ma3Q5By+cPobydamn6"
    b"meDIWgJqNs4/tMGc8497hrLnH7eUce0b/B2lxh4kj7+h+fO/ehd5gaD2KTbXyIrsyB0KwzTV7oK1YJ2/ofLzL/XD3evbbr65"
    b"bf3uD1Xj/OsvpMzwi+fvORgeVVkETEW2rGpqWrUlMsW8rz7iau4QIh1nZ84/k4lEcub888z9Ls4/UcnvADL+ftKcv0fd1R0i"
    b"eixB06x7oyUSbMeSStPEY24XLhyBbrtgdv6Nyu18R/4+4BID1DJwhq1NJ1nPJzkNJjjjoWYBG4td78bz3n8QboDzjSabGX8v"
    b"Z/z9oFsQWR8acsHtuws577+0bDx4Ovv+yxPN6IY4n3P1JeDv42b8fXEJ9uBD0tkzOhaNjo32dBKvrz1jgWTff6ou5v2nkhaA"
    b"GX9v5/wtePMh8vn9PlSc70p9/61o/5vx90sM/mcC8QiAb9uLn35F/mKgkL/b3PN3Ke9fzhcpib8XgpTG3wtAOH+rRfL3gjBA"
    b"Sfz92xfG2A8Vz98LIgRK4+/fvFwH/l4Qfw6JFmVRFqVM8n9mcio0"
)
# ipo_bezier, ipo_ease_in_out: the header's icons for the two graphs.
_GRAPH_ICONS=(
    b"eNrtmS+PwkAQxUdUVCAQCAQCieglF3ISiahAIJDIioqKCj4AjksuDZI0fABEBQKJQCIrkAgEAoGoQCAqeszy50qOtstuyCSkTzb5"
    b"zWyH3ZftAyBXLj59/LgXOXWK/t/uTUOK/m5M79S/s4+iKFh5du3++afj/tN1HTw8r4LoKt9SY88ftH/YP4l/vn8U7QyZ/vf8U/O/"
    b"aVEVmv8D/imVvszpkRUIdJH9x8Fnr6HPRhlagvs/g+dQ2WOvYIv6TyrPJTNMLMDlvyk8n5oHHGGbjIcGFjhoZDzoOMJ1gYwHA3/C"
    b"CR0PYyzQpeNVH32kQsaDhlY2o+OhhxPs0PHK8sRvi2Q81PAQDel4GKCN1eh4dXMqMKfjoYNbqEXHwxxtVKHjNdxCPToeRuhiJTq+"
    b"hNepER3PXCzU6HhlLXeGZHloSdq4LM/O0Eal45mND+h4GErauCxf3J4KLBUy/mzjPToeZif+qNHxFXQxXyXjoYsTHNPxMMECBh1f"
    b"QBsNdTIeNPZJ2SDjoY02dmi+jq876dmCzYIVU3gBWXws6nKSC0ReWWoByXx2tmqxYCXoi96n0nmObFc/54zHqfkltIZUPp4t3utv"
    b"P1QX8Zxx//S1Io1P7h/P2oxdrEAgEIwk8nz9QbV8mf7JPM/8Lzca21sFQvNP49/1vw1eZfrPi5Xlv7lyvUK/QFs5yg=="
)

def layer_icons_gpu():
    import base64,zlib
    alpha=zlib.decompress(base64.b64decode(_ICON_ATLAS))
    mascot=language.mascot_alpha(64)
    graphs=zlib.decompress(base64.b64decode(_GRAPH_ICONS))
    alpha=b''.join(alpha[y*256:y*256+256]+mascot[y*64:y*64+64]+graphs[y*128:y*128+128] for y in range(64))
    buf=gpu.types.Buffer('FLOAT',len(alpha),[a/255 for a in alpha])
    texture=gpu.types.GPUTexture((448,64),format='R8',data=buf)
    info=gpu.types.GPUShaderCreateInfo()
    iface=gpu.types.GPUStageInterfaceInfo('pm_icons')
    iface.smooth('VEC2','uv')
    info.vertex_in(0,'VEC2','corner')
    info.vertex_out(iface)
    info.fragment_out(0,'VEC4','outColor')
    info.sampler(0,'FLOAT_2D','atlas')
    info.push_constant('MAT4','mvp')
    info.push_constant('VEC4','rect')
    info.push_constant('VEC4','tint')
    info.vertex_source("""
        void main() {
            uv=(corner*0.5+0.5+vec2(rect.w,0.0))/vec2(7.0,1.0);
            gl_Position=mvp*vec4(rect.xy+corner*rect.z,0.0,1.0);
        }
    """)
    info.fragment_source("""
        void main() {
            vec2 stepUV=vec2(1.0/7.0,1.0)/(8.0*rect.z);
            float a=0.0;
            for(int j=0;j<4;j++) for(int i=0;i<4;i++)
                a+=texture(atlas,uv+(vec2(i,j)-1.5)*stepUV).r;
            outColor=vec4(tint.rgb,tint.a*a/16.0);
        }
    """)
    shader=gpu.shader.create_from_info(info)
    batch=batch_for_shader(shader,'TRI_FAN',{'corner':[(-1,-1),(1,-1),(1,1),(-1,1)]})
    return shader,batch,texture


class PM_Preferences(bpy.types.AddonPreferences):
    bl_idname=__package__ or __name__
    language:bpy.props.EnumProperty(items=[(code,label,'') for code,label in language.LANGUAGES],
                                    default='ZH',options={'HIDDEN'})
    channel_width:IntProperty(name='图层栏宽度',default=0,min=0,options={'HIDDEN'})
    row_height:IntProperty(name='行距',default=20,min=18,max=36,options={'HIDDEN'})
    parent_width:IntProperty(name='父级列宽度',default=104,min=48,options={'HIDDEN'})
    matte_width:IntProperty(name='遮罩列宽度',default=154,min=70,options={'HIDDEN'})
    value_column:IntProperty(name='数值列位置',default=0,min=0,options={'HIDDEN'})
    value_pitch:IntProperty(name='数值间距',default=0,min=0,options={'HIDDEN'})
    smart_fit:BoolProperty(name='智能适配',default=True,options={'HIDDEN'})
    graph_fill:IntProperty(name='曲线显示高度',default=75,min=50,max=90,options={'HIDDEN'})
    time_frames:BoolProperty(name='标尺显示纯帧数',default=False)
    auto_check:BoolProperty(name='自动检查更新',default=True)
    auto_open:BoolProperty(name='打开工程时自动启用',default=False)
    keep_timing:BoolProperty(name='保持动画时长',default=True,options={'HIDDEN'})
    fx_recent:StringProperty(options={'HIDDEN'})
    toolbox:StringProperty(options={'HIDDEN'})
    console:StringProperty(options={'HIDDEN'})

    def draw(self,ctx):
        layout=self.layout
        layout.prop(self,'auto_open',text=language.native('打开工程时自动启用'))
        layout.prop(self,'time_frames',text=language.native('标尺显示纯帧数'))
        if updates.sys.platform=='win32':
            layout.prop(self,'auto_check',text=updates.tr('自动检查更新','Check for updates automatically'))
            updates.draw(layout)

# Keep the requested width in UI units. Clamping for a temporary resize of
# the editor must not overwrite the user's preference.
_layout_defaults={'channel_width':0,'row_height':20,'parent_width':104,'value_column':0,'value_pitch':0,
                  'smart_fit':True,'graph_fill':75,
                  'matte_width':154,'time_frames':False,'auto_open':False,'keep_timing':True,'fx_recent':'','toolbox':'','console':''}
_column_fields=('value_column','matte_width','parent_width')
_layout_fields=(*_column_fields,'row_height','value_pitch')
_session_layout=_layout_defaults.copy()
def layout_setting(preferences,name,value=None):
    addon=preferences.addons.get(PM_Preferences.bl_idname)
    prefs=addon.preferences if addon else None
    if value is not None:
        _session_layout[name]=value
        if prefs:setattr(prefs,name,value)
    return getattr(prefs,name) if prefs else _session_layout[name]

def channel_width(preferences,value=None):
    return layout_setting(preferences,'channel_width',value)

def fit_width(requested,width):
    default=min(532,max(278,width*.43))
    return min(max(320,requested or default),max(320,width-180))

def display_number(value):
    text=f'{value:.1f}'
    return '0.0' if text=='-0.0' else text

def path_number(value):
    text=f'{value:.5f}'.rstrip('0')
    return text+'0' if text.endswith('.') else text

def precise_number(raw,mult):
    # Shortest displayed decimal that round-trips to the original RNA float.
    original=struct.pack('f',raw)
    for digits in range(1,12):
        text=format(raw*mult,f'.{digits}g')
        if struct.pack('f',float(text)/mult)==original:
            if 'e' in text and 1e-7<=abs(raw*mult)<1e12:
                from decimal import Decimal
                return format(Decimal(text),'f')
            return text
    return repr(raw*mult)

CHANNEL_ERRORS=(ValueError,RuntimeError,TypeError,ReferenceError,IndexError,AttributeError,KeyError)

class ChannelAdjustment:
    """Edit one animated component, including nested RNA and shader sockets."""
    def __init__(self,obj,path,axis,scene):
        if obj.pm_lock or obj.library:raise ValueError('图层已锁定或来自链接库')
        self.effect=None
        if path.startswith('~'):
            slot=self.effect=effects.Slot(obj,path[1:],axis)
            self.start=self.travel=slot.start
            self.minimum,self.maximum,self.step=slot.minimum,slot.maximum,slot.step
            self.frame=scene.frame_current_final
            self.moved=False
            self.fc=self.backup=None
            return
        if path.startswith('!'):
            self.attr=defaults.scalar(obj,path)
            self.owner,raw=defaults.binding(obj,self.attr)
            self.start=self.travel=defaults.scalar_value(self.owner,raw)
            prop=self.owner.bl_rna.properties.get(self.attr)
            self.minimum,self.maximum=(prop.hard_min,prop.hard_max) if prop else (-1e6,1e6)
            if self.attr in defaults.SOCKETS:self.minimum=defaults.lower_bound(obj,self.attr,self.start)
            self.step=max(.001,abs(self.start)*.005)
            self.frame=scene.frame_current_final
            self.moved=False
            self.backup=None
            self.fc=None
            return
        tracks=[fc for fc in animated(obj) if (fc.data_path,fc.array_index)==(path,axis)]
        if len(tracks)!=1:raise ValueError('通道已变更，请重新选择')
        fc=self.fc=tracks[0]
        check_channel(fc)
        owner=self.owner=fc.owner if isinstance(fc,RelatedCurve) else obj
        rna=fc.curve.data_path if isinstance(fc,RelatedCurve) else path
        ad=owner.animation_data
        action=fc.id_data
        if (not owner.is_editable or action.library or action_slot_shared(owner) or
                ad.nla_tracks or fc.lock or fc.mute or extras(fc) or fc.sampled_points or
                (fc.group and (fc.group.lock or fc.group.mute)) or
                fx.blocked(owner,rna,axis)):
            raise ValueError('通道被锁定、共享或由其他动画控制')
        raw=owner.path_resolve(rna)
        if not isinstance(raw,str) and hasattr(raw,'__len__'):raw=raw[axis]
        if not isinstance(raw,(int,float)):raise ValueError('请在来源编辑器修改非数值属性')
        prop=None
        if not rna.endswith('"]'):
            head,_,attr=rna.rpartition('.')
            node=owner.path_resolve(head) if head else owner
            prop=node.bl_rna.properties.get(attr)
            if prop and node.is_property_readonly(attr):raise ValueError('属性为只读')
        self.minimum=getattr(prop,'hard_min',-3.402823466e38)
        self.maximum=getattr(prop,'hard_max',3.402823466e38)
        if isinstance(raw,bool):self.minimum,self.maximum=0,1
        self.integer=isinstance(raw,int)
        self.frame=scene.frame_current+scene.frame_subframe
        self.start=fc.evaluate(self.frame)
        self.step=.1 if self.integer else max(.01,10**(math.floor(math.log10(max(1,abs(self.start))))-2))
        if effects.owns(path):self.step=effects.pace(effects.locate(obj,path),self.start)
        if obj.type=='CURVE' and defaults.dashed(obj) and owner==defaults.dash_modifier(obj).node_group:
            for key in defaults.SOCKETS:
                if defaults.binding(obj,key)[1]==rna:
                    self.minimum=defaults.lower_bound(obj,key,self.start)
                    self.step=max(.001,abs(self.start)*.005)
                    break
        self.travel=self.start
        self.moved=False
        self.backup=None
        self.index=next((j for j,k in enumerate(fc.keyframe_points) if abs(k.co.x-self.frame)<.0001),None)
        self.new=self.index is None
        self.base=None
        self.shapes=strays_at(fc)

    def remember(self,known=()):
        keys=self.fc.keyframe_points
        near=[j for j in (self.index-1,self.index,self.index+1) if 0<=j<len(keys)]
        self.base={j:(tuple(k.co),tuple(k.handle_left),tuple(k.handle_right),k.handle_left_type,k.handle_right_type)
                   for j in near for k in (keys[j],)}
        self.fits={**{j:self.shapes.get(keys[j].co.x,(0,0)) for j in near},**dict(known)}

    def clamp(self,v):
        return min(self.maximum,max(self.minimum,v))

    def apply(self,v):
        v=self.clamp(v)
        if self.effect:
            self.backup=self.start if self.effect.apply(v) else None
            return
        if self.fc is None:
            if self.attr in defaults.SOCKETS:
                sock=defaults.socket(self.owner,self.attr)
                sock.default_value=v
                self.owner.update_tag()
                self.backup=self.start if sock.default_value!=self.start else None
                return
            if self.attr==defaults.OFFSET:
                self.owner['pm_dash_offset']=v
                self.owner.update_tag()
            else:setattr(self.owner,self.attr,v)
            self.backup=self.start if defaults.scalar_value(self.owner,self.attr)!=self.start else None
            return
        if self.integer:v=round(v)
        v=struct.unpack('f',struct.pack('f',v))[0]
        if v==self.start:
            self.restore()
            return
        fc=self.fc
        keys=fc.keyframe_points
        if self.backup is None:
            self.backup=[(tuple(k.co),tuple(k.handle_left),tuple(k.handle_right),k.handle_left_type,k.handle_right_type,
                          k.select_control_point,k.select_left_handle,k.select_right_handle) for k in keys]
        if self.index is None:
            if any(abs(k.co.x-self.frame)<.01 for k in keys):
                self.backup=None
                raise ValueError('距离已有关键帧过近')
            k=keys.insert(self.frame,v,options={'FAST'})
            if len(keys)!=len(self.backup)+1:
                self.restore()
                raise ValueError('距离已有关键帧过近')
            self.index=next(i for i,p in enumerate(keys) if p.as_pointer()==k.as_pointer())
            fc.update()
            self.remember({self.index:(0,0)})
        else:
            if keys[self.index].co.y==v:return
            if self.base is None:self.remember()
            # Start from the first state every time, or a tangent that was
            # refitted on the way would stay so after dragging back.
            for j,(co,l,r,lt,rt) in self.base.items():
                p=keys[j]
                p.handle_left_type=p.handle_right_type='FREE'
                if j==self.index:p.co_ui.y=co[1]
                p.handle_left,p.handle_right=l,r
                p.handle_left_type,p.handle_right_type=lt,rt
            keys[self.index].co_ui.y=v
        settle(keys,self.fits)
        fc.update()
        fc.id_data.update_tag()
        self.owner.update_tag(refresh={'TIME'})

    def restore(self):
        if self.backup is None:return
        if self.fc is None:
            self.apply(self.start)
            self.backup=None
            return
        fc=self.fc
        keys=fc.keyframe_points
        if self.new and self.index is not None:
            keys.remove(keys[self.index],fast=True)
            self.index=None
        self.base=None
        if len(keys)!=len(self.backup):raise ValueError('通道已变更')
        for k,(co,l,r,lt,rt,*_) in zip(keys,self.backup):
            if tuple(k.co)!=co:k.co=co
            if k.handle_left_type!=lt:k.handle_left_type=lt
            if k.handle_right_type!=rt:k.handle_right_type=rt
            k.handle_left=l
            k.handle_right=r
        fc.update()
        for k,(_,l,r,_,_,selected,sl,sr) in zip(fc.keyframe_points,self.backup):
            if tuple(k.handle_left)!=l:k.handle_left=l
            if tuple(k.handle_right)!=r:k.handle_right=r
            k.select_control_point,k.select_left_handle,k.select_right_handle=selected,sl,sr
        fc.id_data.update_tag()
        self.owner.update_tag(refresh={'TIME'})
        self.backup=None


class ChannelBatch:
    def __init__(self,view,ctx,obj,path,axis):
        scene=ctx.scene
        primary=ChannelAdjustment(obj,path,axis,scene)
        self.jobs=[primary]
        self.start=self.travel=primary.start
        self.step,self.frame,self.clamp=primary.step,primary.frame,primary.clamp
        self.moved=False
        plain=path.lstrip('~')
        if effects.owns(plain):
            for other in effects.twins(view,ctx,obj,plain):
                if other!=obj:self.jobs.append(ChannelAdjustment(other,plain if any(c.array_index==axis for c in effects.tracks(other,plain)) else '~'+plain,axis,scene))
            return
        raw=path.split(':',1)[-1]
        supported={'energy','bevel_depth','bevel_factor_start','bevel_factor_end','lens','ortho_scale','sensor_width','display_size','["pm_dash_offset"]'}
        if path.startswith('@') and obj.type=='CURVE' and defaults.dashed(obj):
            raw=next((k for k in defaults.SOCKETS if defaults.binding(obj,k)[1]==raw),raw)
        if raw not in supported.union(defaults.SOCKETS) or not path.startswith(('!','@')):return
        for name in view.targets(ctx,obj.name,True):
            other=scene.objects[name]
            if other==obj or other.type!=obj.type:continue
            attr=raw
            if other.type=='CURVE' and raw in ('bevel_depth',defaults.RADIUS):
                attr=defaults.RADIUS if defaults.dashed(other) else 'bevel_depth'
            if attr not in {k for _,fields in defaults.fields(other) for k,*_ in fields}:continue
            key=defaults.token(other,attr)
            owner,source=defaults.binding(other,attr)
            if any(fc.data_path==source and fc.keyframe_points for fc in curves(owner)):key=f'@{owner.session_uid}:{source}'
            self.jobs.append(ChannelAdjustment(other,key,axis,scene))
    @property
    def backup(self):
        return True if any(job.backup is not None for job in self.jobs) else None
    def apply(self,value,absolute=False):
        for job in self.jobs:job.apply(value if absolute else job.start+(value-self.start))
    def restore(self):
        for job in self.jobs:job.restore()


class NumberField:
    def __init__(self,obj,path,axis,frame,channel=None):
        self.token=('channel_value' if channel else 'value',obj.name,path,axis)
        self.target=obj.as_pointer(),frame
        self.raw=channel.start if channel else getattr(obj,path)[axis]
        self.mult=factor(path,axis,obj)
        self.text=self.original=precise_number(self.raw,self.mult)
        self.anchor=self.start=0
        self.cursor=len(self.text)
        self.rect=None
        self.positions=[]
        self.selecting=self.invalid=False

    def position(self,x):
        if not self.positions:return len(self.text)
        i=min(range(len(self.positions)),key=lambda j:abs(x-self.positions[j]))
        return min(len(self.text),self.start+i)

    def key(self,ctx,e):
        k=e.type
        ctrl=e.ctrl or e.oskey
        lo,hi=sorted((self.anchor,self.cursor))
        if ctrl and k=='A':
            self.anchor,self.cursor=0,len(self.text)
            return
        if k in ('HOME','END','LEFT_ARROW','RIGHT_ARROW'):
            if k=='HOME' or ctrl and k=='LEFT_ARROW':pos=0
            elif k=='END' or ctrl and k=='RIGHT_ARROW':pos=len(self.text)
            elif lo!=hi and not e.shift:pos=lo if k=='LEFT_ARROW' else hi
            else:pos=max(0,min(len(self.text),self.cursor+(1 if k=='RIGHT_ARROW' else -1)))
            self.cursor=pos
            if not e.shift:self.anchor=pos
            return
        insert=''
        if ctrl and k in ('X','C'):
            if hi>lo:ctx.window_manager.clipboard=self.text[lo:hi]
            if k=='C':return
        elif ctrl and k=='V':
            insert=ctx.window_manager.clipboard.strip()
            suffix='%' if self.mult==100 or self.token[2]==spatial.PATH else '°' if self.mult>1 else ''
            if suffix:insert=insert.removesuffix(suffix).strip()
        elif k in ('BACK_SPACE','DEL'):
            if lo==hi:
                if k=='BACK_SPACE':lo=0 if ctrl else max(0,lo-1)
                else:hi=len(self.text) if ctrl else min(len(self.text),hi+1)
        elif not ctrl and not e.alt:
            insert=e.unicode or {'NUMPAD_PERIOD':'.','NUMPAD_MINUS':'-','NUMPAD_PLUS':'+'}.get(k,'')
            if not insert and k.startswith('NUMPAD_') and k[-1].isdigit():insert=k[-1]
            if not insert:return
        else:return
        insert=insert.replace(',','.').replace('−','-')
        if len(self.text)+len(insert)-hi+lo>40 or any(ch not in '+-.0123456789eE' for ch in insert):return
        self.text=self.text[:lo]+insert+self.text[hi:]
        self.cursor=self.anchor=lo+len(insert)
        self.invalid=False

class LayerColumns:
    # One layout for the header, all property rows, hit targets and drag limits.
    # The parent picker can share horizontal space with key controls on narrow panels:
    # the former appears on layer rows, the latter on property rows.
    def __init__(self,L,view):
        self.panel=L
        self.grow=max(0,int(view.width-180-L))
        self.serial=L>=347
        self.full=L>=420
        # The tree starts right after the switches. A layer's color and number
        # sit inside its own row, so folders leave no empty columns.
        self.name=89 if self.full else 83
        text=113 if self.full else 102 if self.serial else 74
        # Property rows use the area under the matte picker too. Reserve
        # three normal-width percentages before allocating the parent field.
        self.low=text+46
        self.spacing=18 if L>=359 else 14
        reserve=3*44+7
        self.parent_max=L-(self.low+reserve+3*self.spacing if self.full else min(278 if self.serial else 208,L-58))
        self.parent_size=min(self.parent_max,view.parent_width)
        self.parent=L-self.parent_size
        self.keys=(self.parent if self.full else L-24)-3*self.spacing
        self.matte_min=94 if self.full else 70
        room=self.parent-self.low-46
        # In compact mode give back indentation before sacrificing the figures.
        self.high=int(min(self.keys-reserve,self.parent-46-(self.matte_min if room>=self.matte_min else 0)))
        self.low=min(text+26,self.high)
        # Reserve about half the area before the navigation buttons for values.
        reserve=max(145,min(199,round(self.keys*.51)))
        preferred=max(text+46,min(L*.40,self.keys-reserve))
        self.value=round(max(self.low,min(self.high,view.value_column or preferred)))
        self.start=self.value+5
        self.available=self.keys-self.start-2
        # Indent follows panel size, not the dragged column, until labels need room.
        self.label=max(37,min(124,round(L*.22),self.value-65))
        self.heading=max(25,min(84,self.label-24))
        self.delta_heading=max(37,self.label-14)
        self.delta_label=max(self.label,min(self.label+22,self.value-46))
        self.margins=self.heading,self.label
        self.matte_max=int(self.parent-self.value-46)
        self.matte_size=min(max(self.matte_min,view.matte_width),self.matte_max) if self.matte_max>=self.matte_min else 0
        self.matte=self.parent-self.matte_size
        # Zero uses natural text widths. Manual spacing is a minimum, never
        # a reason to stretch or squeeze the text.
        self.pitch=view.value_pitch
        self.current={'value_column':self.value,'matte_width':self.matte_size,'parent_width':self.parent_size}
        self.dividers={'value_column':self.value}
        if self.matte_size:self.dividers['matte_width']=self.matte
        self.dividers['parent_width']=self.parent

    def nest(self,x):
        """Indent property rows under a layer whose name starts at x, as far as the value column allows."""
        heading,label=self.margins
        self.label=max(label,min(x+33,self.start-60))
        self.heading=max(heading,min(x,self.label-33))
        self.delta_heading=self.label-6
        self.delta_label=max(self.label,min(self.label+22,self.start-46))

    def bounds(self,name):
        if name=='row_height':return 18,36
        if name=='matte_width':return self.matte_min,self.matte_max
        if name=='value_column':return self.low,self.high
        return 48,self.parent_max


def stretch(moved,slack):
    """Twice the size every 160 units. A little slack keeps a drag along one axis from disturbing the other."""
    return 2**max(-12,min(12,math.copysign(max(0,abs(moved)-slack),moved)/160))

def playback_redraw(scene,*_):
    # Blender can update just its native playhead overlay without invoking
    # the timeline POST_PIXEL callback. Request the region on real frames,
    # never a continuous timer, dependency update or full-window redraw.
    view=runner
    if not view or current_thread() is not main_thread():return
    try:
        if view.win.scene==scene and view.win.screen.is_animation_playing:
            view.reg.tag_redraw()
    except ReferenceError:pass

def playback_end(*_):
    if runner:
        try:
            runner.play_preview=None
            runner.reg.tag_redraw()
        except ReferenceError:pass

def graph_dot_batches():
    """Antialiased dots or hollow handle tips in bounded batches."""
    info=gpu.types.GPUShaderCreateInfo()
    iface=gpu.types.GPUStageInterfaceInfo('pm_graph_dots')
    iface.smooth('VEC2','localPos')
    info.vertex_in(0,'VEC2','center')
    info.vertex_in(1,'VEC2','corner')
    info.vertex_out(iface)
    info.fragment_out(0,'VEC4','outColor')
    info.push_constant('MAT4','mvp')
    info.push_constant('FLOAT','radius')
    info.push_constant('FLOAT','border')
    info.push_constant('VEC4','ink')
    info.vertex_source("""
        void main() {
            localPos=corner*(radius+1.5);
            gl_Position=mvp*vec4(center+localPos,0.0,1.0);
        }
    """)
    info.fragment_source("""
        void main() {
            float d=length(localPos)-radius;
            if (border>0.0) {
                vec4 edge=ink*smoothstep(-0.7,0.7,d+border);
                outColor=vec4(edge.rgb,edge.a*(1.0-smoothstep(-0.7,0.7,d)));
            } else {
                outColor=vec4(ink.rgb,ink.a*(1.0-smoothstep(-0.72,0.72,d)));
            }
        }
    """)
    shader=gpu.shader.create_from_info(info)
    corners=[(-1,-1),(1,-1),(1,1),(-1,-1),(1,1),(-1,1)]
    @lru_cache(maxsize=48)
    def disks(coords,unit):
        centers=[(x*unit,y*unit) for x,y in coords]
        return batch_for_shader(shader,'TRIS',{'center':[c for c in centers for _ in corners],
                                              'corner':corners*len(centers)})
    return shader,disks

def ui_batches():
    # Bound to one editor session. Cache geometry, not colors or animation
    # data. Only the moving playhead needs new buffers on a typical frame.
    solid=gpu.shader.from_builtin('UNIFORM_COLOR')
    pen=gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    @lru_cache(maxsize=512)
    def rect(x,y,w,h):
        return batch_for_shader(solid,'TRI_FAN',{'pos':[(x,y),(x+w,y),(x+w,y+h),(x,y+h)]})
    @lru_cache(maxsize=1536)
    def stroke(points,unit):
        return batch_for_shader(pen,'LINE_STRIP',{'pos':[(x*unit,y*unit,0.) for x,y in points]})
    @lru_cache(maxsize=16)
    def grid(rects):
        verts=[]
        for x,y,w,h in rects:
            verts.extend(((x,y),(x+w,y),(x+w,y+h),(x,y),(x+w,y+h),(x,y+h)))
        return batch_for_shader(solid,'TRIS',{'pos':verts})
    return solid,pen,rect,stroke,grid


class HandleTile:
    """A pixel-aligned part of the editor, valid only within one gesture."""
    def __init__(self,w,h,bottom=0,left=0):
        self.left=left
        self.size=w,h
        self.texture=gpu.types.GPUTexture((w,h),format='RGBA8')
        self.texture.filter_mode(False)
        self.shader=gpu.shader.from_builtin('IMAGE')
        self.batch=batch_for_shader(self.shader,'TRI_FAN',{
            'pos':[(left,bottom),(left+w,bottom),(left+w,h),(left,h)],
            'texCoord':[(0,bottom/h),(1,bottom/h),(1,1),(0,1)]})

    @contextlib.contextmanager
    def capture(self,fb,pad,color):
        viewport=gpu.state.viewport_get()
        scissor=gpu.state.scissor_get()
        try:
            with fb.bind():
                # Preserve region coordinates for polylines, font glyphs and icons.
                gpu.state.viewport_set(-pad-self.left,0,*viewport[2:])
                gpu.state.scissor_set(0,0,*self.size)
                fb.clear(color=color)
                yield
        finally:
            gpu.state.viewport_set(*viewport)
            gpu.state.scissor_set(*scissor)

    def blit(self,blend='NONE'):
        old=gpu.state.blend_get()
        try:
            gpu.state.blend_set(blend)
            self.shader.bind()
            self.shader.uniform_sampler('image',self.texture)
            self.batch.draw(self.shader)
        finally:gpu.state.blend_set(old)


def key_indicators(channels,current):
    """State of the diamond, previous and next controls for a property."""
    here=before=after=False
    for _,fc in channels:
        keys=fc.keyframe_points
        if not keys:continue
        before|=keys[0].co.x<current-.0001
        after|=keys[-1].co.x>current+.0001
        lo,hi=0,len(keys)
        while lo<hi:
            mid=(lo+hi)//2
            if keys[mid].co.x<current-.0001:lo=mid+1
            else:hi=mid
        here|=lo<len(keys) and abs(keys[lo].co.x-current)<.0001
    return here,before,after


class SeekPreview:
    """Layout and drawing data for a ruler press or a playback run. No RNA."""
    repaint=True
    frame=layer_page=sheet=plot=None

    def clear(self):
        self.layer_page=self.sheet=self.plot=self.shelf=None
        self.folders={}

    def draw_plot(self,view,key,draw,unit,top,bottom,x,frame_x,gaps):
        # Projected curves do not depend on the playhead. The cache key
        # includes the already validated Trace objects, in drawing order.
        tile=self.plot
        if tile and key==tile.key:
            tile.blit('ALPHA_PREMULT')
            view.hit.extend(tile.hits)
            view.dots.extend(tile.dots)
            view._segments=None
            view.grip_ids.update(tile.grips)
            view.speed_rows.update(tile.speeds)
            view.junctions.update(tile.joints)
            view.ticks=tile.ticks
            # Clip only the cursor, using this frame's position, not the one
            # at which the static plot was painted.
            gaps.extend((y,y+15) for a,b,y in tile.labels if a<x<b)
            gaps.extend((y-6,y+6) for cx,y in tile.tips if abs(cx-frame_x)<=6)
            return tile.overflow
        self.plot=None
        # Keep the original viewport origin. Shifting a large bundle of
        # subpixel strokes by an integer can still change edge rasterization.
        w,h=round(view.far*unit)+16,round((top+10)*unit)
        if w*h>8388608 or min(w,h)<=0 or getattr(self,'no_plot',False):
            return draw()
        try:
            tile=HandleTile(w,h,bottom=round(bottom*unit))
            fb=gpu.types.GPUFrameBuffer(color_slots=tile.texture)
        except (RuntimeError,ValueError,TypeError,AttributeError):
            self.no_plot=True
            return draw()
        start=len(view.hit)
        tile.labels,tile.tips=[],[]
        with tile.capture(fb,view.pad,(0.,0.,0.,0.)):
            tile.overflow=draw(tile)
        tile.key=key
        tile.hits=view.hit[start:]
        tile.dots=view.dots.copy()
        tile.grips=view.grip_ids.copy()
        tile.speeds=view.speed_rows.copy()
        tile.joints=view.junctions.copy()
        tile.ticks=view.ticks
        tile.blit('ALPHA_PREMULT')
        self.plot=tile
        return tile.overflow


class PlaybackPreview(SeekPreview):
    """Reuse static pixels during transport, independently of mouse seeking."""
    row_hover=None
    shelf_hover=None

    def pointer(self,view,x,y,hot,top,rh):
        # Playback leaves hover feedback enabled. Remember the row under
        # the pointer, including the edge of an overlapping control.
        key=hot and hot[0]=='key' and not view.mode
        self.row_hover=(int((top-y)//rh),x,y,hot) if (0<=x<=view.L or key) and 0<=y<=top+9 else None
        mouse=getattr(view,'mouse',(-1,-1))
        shelf=mouse if view.toolbox.inside(*mouse) else None
        if self.shelf_hover!=shelf:
            self.shelf=None
            self.shelf_hover=shelf


class NavigationPreview(PlaybackPreview):
    """Shared drawing state for one pan, zoom or series of wheel steps."""
    until=0.
    rows_only=False

    def __init__(self):
        self.clear()

    def clear(self):
        super().clear()
        self.strips={}
        self.index=None
        self.scrolling=False

    def window(self,view,ctx,scope):
        page=self.layer_page
        if not page or page.scope==scope:return page
        # A vertical pan changes just the scroll position. Other layout
        # changes still need a fresh pass through the Outliner.
        if not self.index or page.scope[:3]!=scope[:3] or page.scope[4:]!=scope[4:]:return
        page=shallow_copy(page)
        page.scope=scope
        if not self.index.move(page,view.scroll,view.page_count,view,ctx.scene,ctx.view_layer.objects,self.folders):return
        self.sheet=None
        self.scrolling=True
        return page

    def remember(self,page,rows,start,count,depth):
        # Navigation may start after a long idle period. Seed it from
        # the last painted page, without retaining object or F-curve RNA.
        if page:
            self.layer_page=shallow_copy(page)
            self.layer_page.scope=self.scope
        else:self.layer_page=folders.GraphPage(self.scope,rows,start,count,depth)

    def active(self,view):
        if view.drag:
            return view.drag[0][0] in ('zoom','graph_pan','pan','scroll')
        return time.monotonic()<self.until


class HandleRows(HandleTile):
    """Repaint rows and hit regions when their displayed values change."""
    def __init__(self,w,h,bottom):
        super().__init__(w,h,bottom)
        self.starts=[]
        self.omitted=None
        self.split=set()

    @staticmethod
    def strip(obj,i,c):
        # The key glyphs on the right stay put while the readout on the
        # left changes. Validate the actual curves before reusing either
        # the glyphs or their click targets.
        if i==-2:channels=c[-1]
        elif i>=0:channels=((i,c[3] if len(c)==5 else c[1]),)
        else:return None
        values=[]
        for index,fc in channels:
            if not fc:return None
            state=graph_view.curve_state(fc)
            if state is None:return None
            values.append((index,state))
        if values:return obj.session_uid,i,values

    @staticmethod
    def key(obj,i,c,now,moving,seeking):
        if i==-11:return i,c.uid
        if i==-1:return i,obj.session_uid,obj.name,obj.hide_viewport,obj.hide_get()
        if i in (-4,-5,-6,-7):return i,obj.session_uid,c
        indicators=None
        if seeking:
            # The previous/next arrows and the key diamond can change even
            # when the value is constant. Default rows use remapped time.
            if i==-9 and c[-1]:return None
            if i==-2:indicators=key_indicators(c[-1],now)
            elif i>=0:
                fc=c[3] if len(c)==5 else c[1]
                if not fc:return None
                indicators=key_indicators(((i,fc),),now)
        # A retimed point can change the key indicator even on a flat
        # curve. Include shared actions and all components of a merged row.
        if moving:
            if i in (-2,-9):
                if any(fc.as_pointer() in moving for _,fc in c[-1]):return None
            elif i>=0:
                fc=c[3] if len(c)==5 else c[1]
                if fc.as_pointer() in moving:return None
        if i==-9 and c[0]!='RGB':
            attr,label,suffix,owner,raw,_=c
            return i,obj.session_uid,attr,label,suffix,raw,defaults.scalar_value(owner,raw)
        if i==-2 or (i>=-3 and len(c)==5):
            path=c[0]
            if i==-2:return i,obj.session_uid,path,tuple(getattr(obj,path)),indicators
            axis=c[2]
            return i,obj.session_uid,path,axis,getattr(obj,path)[axis],indicators
        if i>=0 and len(c)==2:
            label,fc=c
            source=fc.owner if isinstance(fc,RelatedCurve) else obj
            path=fc.curve.data_path if isinstance(fc,RelatedCurve) else fc.data_path
            if (fc.data_path!=spatial.PATH and not effects.owns(path) and not fc.modifiers
                    and not fx.state(source,path,fc.array_index)):
                # The channel painter reads the evaluated F-curve at this
                # exact frame. A changing lens or custom value still redraws.
                return i,obj.session_uid,label,fc.data_path,fc.array_index,fc.evaluate(now),indicators
        # Keep expression, modifier and text controls live.
        return None

    def draw_static(self,keys,top,rh,unit,split,left):
        # Leave the original grid visible through moving rows. Blitting a
        # whole sheet then drawing over it would leave the old key behind.
        omitted=tuple(i for i,k in enumerate(keys) if k is None or k!=self.keys[i])
        if self.omitted!=omitted or split!=self.split:
            self.split=split
            w,h=self.size
            pos=[]
            start=0
            for i in (*omitted,len(keys)):
                if i>start:
                    a,b=round((top-i*rh)*unit),round((top-start*rh)*unit)
                    pos.extend(((0,a),(w,a),(w,b),(0,a),(w,b),(0,b)))
                if i in split:
                    a,b=round((top-(i+1)*rh)*unit),round((top-i*rh)*unit)
                    pos.extend(((left,a),(w,a),(w,b),(left,a),(w,b),(left,b)))
                start=i+1
            self.batch=batch_for_shader(self.shader,'TRIS',{
                'pos':pos,'texCoord':[(x/w,y/h) for x,y in pos]}) if pos else None
            self.omitted=omitted
            self.dynamic=set(omitted)
        if self.batch:self.blit(self.blend)

    def reuse(self,row,obj,i,c,view,ry,rh,targets):
        if not hasattr(self,'records'):
            self.starts.append(tuple(map(len,targets)))
            return False
        if row in self.dynamic:return False
        for target,values in zip(targets,self.records[row]):target.extend(values)
        if i==-11:view.folder_rows.append((ry,ry+rh,c.uid))
        elif i!=-8:view.layer_rows.append((ry,ry+rh,obj.name))
        return True


@contextlib.contextmanager
def handle_rows(view,handle,visible,top,rh,unit,now,targets):
    """Reuse just the layer list in graphs and full rows in the timeline."""
    timeline=not view.mode
    w,h=round((view.far if timeline else view.L)*unit),round(top*unit)
    bottom=max(0,round((top-len(visible)*rh)*unit))
    if not handle or len(visible)<3 or w*h>8388608 or h<=bottom or getattr(handle,'no_rows',False):
        yield None
        return
    moving=getattr(handle,'moving',())
    seeking=isinstance(handle,SeekPreview)
    sheet=getattr(handle,'sheet',None)
    if sheet and len(sheet.keys)==len(visible):
        strips=[sheet.strip(*item) for item in visible] if seeking and timeline else []
        keys=[sheet.key(obj,i,c,now,moving,seeking) for obj,i,c in visible]
        split=set()
        for i,sig in enumerate(strips):
            if sig and sig==sheet.strips[i]:
                if keys[i] is None or keys[i]!=sheet.keys[i]:split.add(i)
            elif sheet.strips[i] or visible[i][1]>=0 or visible[i][1]==-2:
                keys[i]=None
        if isinstance(handle,PlaybackPreview) and handle.row_hover!=sheet.row_hover:
            # Repaint both ends of the hover transition without recreating
            # a full-width texture for every pixel of mouse travel.
            for item in (sheet.row_hover,handle.row_hover):
                if not item:continue
                for i in range(max(0,item[0]-1),min(len(keys),item[0]+2)):
                    keys[i]=None
                    split.discard(i)
        sheet.draw_static(keys,top,rh,unit,split,round(view.L*unit))
        view.name_at.update(sheet.names)
        view.name_spans.update(sheet.spans)
        yield sheet
        return
    try:
        sheet=HandleRows(w,h,bottom)
        fb=gpu.types.GPUFrameBuffer(color_slots=sheet.texture)
    except (RuntimeError,ValueError,TypeError,AttributeError):
        handle.no_rows=True
        yield None
        return
    sheet.row_hover=getattr(handle,'row_hover',None)
    sheet.strips=[sheet.strip(*item) for item in visible] if seeking and timeline else []
    sheet.keys=[sheet.key(obj,i,c,now,moving,seeking) for obj,i,c in visible]
    sheet.blend='ALPHA_PREMULT' if timeline else 'NONE'
    with sheet.capture(fb,view.pad,(0.,0.,0.,0.) if timeline else rgb(SIDE)):
        yield sheet
    sheet.starts.append(tuple(map(len,targets)))
    sheet.records=[tuple(t[a:b] for t,a,b in zip(targets,first,last))
                   for first,last in zip(sheet.starts,sheet.starts[1:])]
    sheet.names=view.name_at.copy()
    sheet.spans=view.name_spans.copy()
    sheet.blit(sheet.blend)
    handle.sheet=sheet


def paint_handle_shelf(view,ui,top,preview):
    # The curve library floats over the graph. Retain only the panels and
    # tabs, leaving the curve and the playhead visible in the gaps.
    shelf=view.toolbox
    page=shelf.get('curves')
    if (not preview or not page or shelf.sliding or shelf.drag or page.drag or page.field
            or view.popup or getattr(preview,'no_shelf',False)):
        if preview:preview.shelf=None
        return shelf.paint(view,ui,top)
    key=(shelf.left,shelf.full,shelf.floor,page.scroll,page.mode,page.curve,page.picked,
         tuple(page.stack),frozenset(shelf.folded),bool(page.gone))
    tile=getattr(preview,'shelf',None)
    if tile and tile.key==key:
        page.ui=ui
        view.hit.extend(tile.hits)
        tile.blit('ALPHA_PREMULT')
        return
    left=max(0,math.floor(shelf.left*ui.unit)-2)
    w,h=math.ceil(shelf.full*ui.unit)-left+1,round(top*ui.unit)
    if w*h>4194304 or min(w,h)<=0:return shelf.paint(view,ui,top)
    try:
        tile=HandleTile(w,h,left=left)
        fb=gpu.types.GPUFrameBuffer(color_slots=tile.texture)
    except (RuntimeError,ValueError,TypeError,AttributeError):
        preview.no_shelf=True
        return shelf.paint(view,ui,top)
    start=len(view.hit)
    with tile.capture(fb,view.pad,(0.,0.,0.,0.)):
        shelf.paint(view,ui,top)
    tile.hits=view.hit[start:]
    tile.key=key
    tile.blit('ALPHA_PREMULT')
    preview.shelf=tile

def probe_redraw():
    # Request one redraw after the pointer settles on a curve or control.
    if runner and runner.tip_due:
        wait=runner.tip_due-time.monotonic()
        if wait>0:return wait
        try:runner.reg.tag_redraw()
        except ReferenceError:pass

def fit_redraw():
    # A notice can be sleeping for 150 ms. Never queue a zoom behind it.
    # One paint requests at most one successor, and only for this region.
    view=runner
    if view and view.mode and view.framing.origin:
        try:view.reg.tag_redraw()
        except ReferenceError:pass

def park_native():
    # Operators cannot run while drawing, so the view is moved right after.
    if runner:
        try:runner.park()
        except (RuntimeError,ReferenceError):pass

def finish_zoom():
    # A wheel or key sequence has no release event. Drop the transient
    # GPU buffers and paint the final frame once, even with a still mouse.
    if not runner or not runner.zoom_preview or runner.drag:return None
    remaining=runner.zoom_preview.until-time.monotonic()
    if remaining>0:return remaining
    runner.zoom_preview=None
    try:runner.reg.tag_redraw()
    except (ReferenceError,RuntimeError):pass
    return None


def feedback_redraw():
    # Redraw only until the current accent, notice or warning expires.
    if not runner:return None
    try:
        runner.area.tag_redraw()
        if time.monotonic()<runner.feedback_until:return .016
        if runner.notice:
            remaining=runner.notice[0]-time.monotonic()
            if remaining>0:return min(.15,remaining)
        if runner.drag_warning:
            remaining=runner.drag_warning[0]-time.monotonic()
            if remaining>0:return min(.15,remaining)
    except (ReferenceError,RuntimeError):pass
    return None


class PM_View(bpy.types.Operator):
    bl_idname='pm.view'
    bl_label='PotatoKey'
    @classmethod
    def description(cls,ctx,properties):
        return language.native('单击打开或关闭 PotatoKey，右键切换语言')
    bl_options={'INTERNAL'}
    def invoke(self,ctx,event):
        global runner
        if runner:
            runner.stop()
            return {'FINISHED'}
        if ctx.area.type!='DOPESHEET_EDITOR' or ctx.area.ui_type!='TIMELINE':
            return {'CANCELLED'}
        self.area=ctx.area
        self.space=ctx.space_data
        self.channels=self.space.show_region_channels
        self.sidebar=self.space.show_region_ui
        self.space.show_region_channels=False
        self.space.show_region_ui=False
        self.win=ctx.window
        self.scene_id=ctx.scene.session_uid
        self.scene_views={}
        self.failures={}
        self.notice=None
        self.tip_rect=None
        self.tip_text=''
        self.restore_scroll=False
        self.comp_from={}
        self.comp_history=[]
        self.comp_has_parent=bool(comps.parents(ctx.scene))
        self.reg=next(r for r in ctx.area.regions if r.type=='WINDOW')
        self.origin=self.reg.view2d.region_to_view(0,0)[0]
        self.locked_time=ctx.space_data.show_locked_time
        ctx.space_data.show_locked_time=False
        # An expanded summary makes the native list taller, with its own scrollbar.
        self.expanded_summary=ctx.space_data.dopesheet.show_expanded_summary
        ctx.space_data.dopesheet.show_expanded_summary=False
        self.park(ctx.scene)
        self.obj=ctx.object.name if ctx.object and (ctx.mode!='OBJECT' or ctx.object.select_get()) else ''
        self.native_selection=None
        self.picked_here=False  # Picked in the timeline, not in the viewport.
        self.editor=None
        self.editors={}
        self.folded_expr=set()
        self.undone=False
        self.viewport_click=False
        self.idx=self.key=self.mode=self.scroll=0
        self.drag=self.seek_drag=self.play_preview=self.zoom_preview=self.zoom_seed=None
        self.extra=set()
        self.solo=set()
        self.solo_views={}
        self.solo_context=None
        self.solo_resume=None
        self.transform_closed=set()
        self.sections_closed=set()
        self.lastmode=2
        self.graph_tips=True
        self.smart_fit=layout_setting(ctx.preferences,'smart_fit')
        self.graph_fill=layout_setting(ctx.preferences,'graph_fill')
        self.graph_cache=graph_view.TraceCache()
        self.graph_page=None
        self.reuse_page=False
        self.framing=graph_view.Framing()
        self.graph_solo=None
        self.solo_keys=None
        self.batch_grips=False
        self.grip_ids={}
        self.junctions={}
        self.fit_button=None
        self.tip_due=0.
        self.probe=None
        self.lock_height=None
        self.height_fixed=False # Automatic height is off, not just moved by hand.
        self.shown_curves=None  # What the last drawing of the graph showed.
        self.graph_press=False  # A click in the graph may narrow what it shows.
        self.full_lights=False
        self.axis=-1
        self.marked=set()
        self.graph_scope=set()
        self.graph_pool=[]      # Every property shown because whole layers are selected.
        self.pool_full=False
        self.gains={}           # Display factors, only while units are mixed.
        self.curve_inks={}      # One color per property, only while several are shown.
        self.anchor_rows=()
        self.value_axes={}
        self.group_handles={}
        self.group_segments={}
        self.group_rates={}
        self.speed_rows={}    # Split point metadata -> (incoming y, outgoing y).
        self.speed_picks={}   # A time selection can target just one of those speeds.
        self.box_speeds={}
        self.last_graph_click=None
        self.pending_link=None
        self.press_range=None
        self.graph_motion=None
        self.box_preview=None
        self.box_original=None
        self.tag_selection=None
        self.tag_hits=[]
        self.scene_hits=[]
        self._segments=[]
        self.single_on_release=None
        self.dots=[]
        self.property_bands=[]
        self.opened={self.obj} if self.obj else set()
        self.popup=None
        self.search_closed=False  # This very click has just closed the effect search.
        self.menu_open=False      # Blender's menu with the effects is open
        self.toolbox=toolbox.Shelf()
        self.fx_open={}       # (layer, effect) -> unfolded by hand
        self.fx_more=set()    # Effects showing their rarer settings.
        self.fx_seen={}       # What the drawn effect rows said.
        self.fx_tokens=set()
        self.fx_reveal=None
        self.pop_hits=[]
        self.layer_names={}
        self.layer_rows=[]
        self.folds={}  # Collection session UID -> open; missing means collapsed.
        self.folder_open={}
        self.home=folders.ROOT  # The one collection everything lies in. Folding all leaves it open.
        self.inner=set()
        self.folder_cache={}
        self.unfolded=False  # Any fold open where it can be seen.
        self.folder_rows=[]
        self.layer_numbers={}
        self.containers={}
        self.trails={}     # Row -> color of each level above it, None for parenting.
        self.treeing=False
        self.nests={}      # Layer -> (UID, open) when other layers are parented to it.
        self.childless=set()
        self.isolated=folders.ROOT  # Show one folder only.
        self.veiled=set()
        self.peek=set()    # Shown under a collapsed folder because it is selected.
        self.pinned=set()  # Shown under a collapsed folder because U opened it.
        self.drop_folder=self.drop_label=None
        self.last_name_click=('',0.,0.,0.)
        self.reveal=True
        self.axes=set()
        self.layers=[]
        self.hide_shy=False
        self.shy_scenes=set()
        self.drop_line=None
        self.picked=[]
        self.move_names=()
        self.reach=None     # What follows the strips being dragged: modes, reasons, shared data
        self.strip_units=()       # Folders whose ends are being dragged.
        self.folder_picks=set()   # Folders selected as folders, by id.
        self.pick_layers=[]
        self.box_folders=()
        self.strip_click_only=False
        self.shift_press=False
        self.range_anchor=None
        self.key_anchor=None
        self.property_order=[]
        self.prop=None
        self.filt={}
        self.renaming=None
        self.number_edit=None
        self.mouse_at=None      # Last place of the mouse in the window
        self.naming=False       # The name of the picked marker was opened
        for name in _layout_fields:
            setattr(self,name,layout_setting(ctx.preferences,name))
        self.show_wave=True
        self.time_frames=bool(layout_setting(ctx.preferences,'time_frames'))
        self.only=False
        self.search=''
        self.speed_view=None
        self.value_view=None
        self.fit_scope=(),0.,0.
        self.fit_marks=set()
        self.mirror_free=None
        self.zoom(ctx.scene)
        self.live=None
        self.adjustment=None
        self.curve_live={}
        self.handle_drag=None
        self.key_drag=None
        self.panel_width=channel_width(ctx.preferences)
        self.pointer=None
        self.hot=None
        self.ghost=[]
        self.snap_target=self.snap_row=None
        self.point_snap=None
        self.ticks=[]           # Heights of the graph's ruler lines
        self.drop_on_release=None
        self.feedback_until=0.
        self.drag_warning=None
        self.divider_cursor=False
        self.layout_click=None
        self.divider_click=None
        self.unit=1.0
        self.H=self.reg.height
        self.hit=[]
        self.restore_view(ctx.scene)
        self.handle=bpy.types.SpaceDopeSheetEditor.draw_handler_add(self.paint,(),'WINDOW','POST_PIXEL')
        runner=self
        folders.adopt(ctx.scene)
        self.begin_auto_key(ctx.scene)
        bpy.app.handlers.frame_change_post.append(playback_redraw)
        bpy.app.handlers.animation_playback_post.append(playback_end)
        ctx.window_manager.modal_handler_add(self)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}
    def number_input(self,ctx,e,x,y):
        field=self.number_edit
        _,name,path,axis=field.token
        obj=ctx.scene.objects.get(name)
        k=e.type
        press=e.value in ('PRESS','DOUBLE_CLICK')
        self.area.tag_redraw()
        if (not obj or self.obj!=name or field.target!=(obj.as_pointer(),ctx.scene.frame_current_final)
                or k=='WINDOW_DEACTIVATE' or (press and k in ('ESC','RIGHTMOUSE'))):
            self.number_edit=None
            return k!='WINDOW_DEACTIVATE'
        if field.selecting and k=='MOUSEMOVE':
            field.cursor=field.position(x)
            return True
        if k=='LEFTMOUSE' and not press:
            field.selecting=False
            return True
        if not press:return True
        if k=='LEFTMOUSE' and field.rect:
            a,b,w,h=field.rect
            if a<=x<a+w and b<=y<b+h:
                if e.value=='DOUBLE_CLICK':
                    field.anchor,field.cursor=0,len(field.text)
                else:
                    field.cursor=field.position(x)
                    if not e.shift:field.anchor=field.cursor
                    field.selecting=True
                return True
        if k not in ('RET','NUMPAD_ENTER','TAB','LEFTMOUSE'):
            field.key(ctx,e)
            return True
        try:
            value=float(field.text)/field.mult
            if not math.isfinite(value) or abs(value)>3.4028234663852886e38:raise ValueError
            if path=='color':value=max(0,min(1,value))
        except ValueError:
            if k=='LEFTMOUSE':self.number_edit=None
            else:field.invalid=True
            return k!='LEFTMOUSE'
        self.number_edit=None
        if field.text!=field.original and struct.pack('f',value)!=struct.pack('f',field.raw):
            channel=field.token[0]=='channel_value'
            split=channel or (name,path) in self.axes
            if channel:
                batch=None
                try:
                    batch=ChannelBatch(self,ctx,obj,path,axis)
                    batch.apply(value,True)
                    path_keys.seat_all(ctx.scene)
                    self.sync_handle()
                    bpy.ops.ed.undo_push(message='PotatoKey · 修改属性值')
                    result={'FINISHED'}
                except CHANNEL_ERRORS as exc:
                    if batch:batch.restore()
                    self.report({'WARNING'},str(exc))
                    return True
            else:result=self.edit('property',value=path,delta=axis,x=value,grouped=not split)
            if not result or 'FINISHED' not in result:return True
            self.focus(ctx,path,axis if split else -1)
            self.redraw_views()
        if k=='TAB':
            cells=[a for *_,a in self.hit if a[0]==field.token[0] and a[1]==name]
            if field.token in cells and len(cells)>1:
                _,_,p,i=cells[(cells.index(field.token)+(-1 if e.shift else 1))%len(cells)]
                channel=None
                if field.token[0]=='channel_value':
                    try:channel=ChannelAdjustment(obj,p,i,ctx.scene)
                    except CHANNEL_ERRORS as exc:
                        self.report({'WARNING'},str(exc))
                        return True
                self.focus(ctx,p,i if channel or (name,p) in self.axes else -1)
                self.number_edit=NumberField(obj,p,i,ctx.scene.frame_current_final,channel)
        return k!='LEFTMOUSE'

    def begin_name(self,obj):
        if obj.pm_lock or not obj.is_editable:return
        uid,name=obj.session_uid,obj.name
        def rename(text):
            if (ob:=bpy.context.scene.objects.get(name)) and ob.session_uid==uid:self.layer_edit('rename',name,value=text)
        self.ask_name(uid,name,rename)

    def ask_name(self,uid,name,done):
        """A layer's or a folder's name, typed over its row."""
        spot=self.name_at.get(uid)
        if not spot:return
        x,y,w,h=spot
        self.renaming=uid
        self.last_name_click=('',0.,0.,0.)
        def finish(text):
            if text.strip() and text.strip()!=name:done(text.strip())
        native_text.ask(self,name,x-7,y+h/2,min(w,260),finish)

    def begin_search(self):
        spot=next(((x,y,w,h) for x,y,w,h,k in reversed(self.hit) if k==('search',)),None)
        if not spot:return
        x,y,w,h=spot
        def find(text):
            self.search=text
            self.scroll=0
            self.reveal=False
        native_text.ask(self,self.search,x,y+h/2,w,find,True,'搜索图层')

    def search_input(self,ctx,e,x,y,inside):
        """The keys of the small fields that this add-on draws itself. self is the field."""
        k=e.type
        press=e.value in ('PRESS','DOUBLE_CLICK')
        if k in ('LEFTMOUSE','RIGHTMOUSE','MIDDLEMOUSE') or k in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE','WHEELUPMOUSE','WHEELDOWNMOUSE'):return False
        if not press:return True
        text=self.search
        lo,hi=sorted((self.search_anchor,self.search_cursor))
        self.area.tag_redraw()
        if k in ('ESC','RET','NUMPAD_ENTER','TAB'):return True
        ctrl=e.ctrl or e.oskey
        if ctrl and k in ('A','F'):
            self.begin_search()
            return True
        if k in ('HOME','END','LEFT_ARROW','RIGHT_ARROW'):
            if k=='HOME' or ctrl and k=='LEFT_ARROW':pos=0
            elif k=='END' or ctrl and k=='RIGHT_ARROW':pos=len(text)
            elif lo!=hi and not e.shift:pos=lo if k=='LEFT_ARROW' else hi
            else:pos=max(0,min(len(text),self.search_cursor+(1 if k=='RIGHT_ARROW' else -1)))
            self.search_cursor=pos
            if not e.shift:self.search_anchor=pos
            return True
        if ctrl and k in ('C','X'):
            if hi>lo:ctx.window_manager.clipboard=text[lo:hi]
            if k=='C':return True
            insert=''
        elif ctrl and k=='V':insert=ctx.window_manager.clipboard
        elif k in ('BACK_SPACE','DEL'):
            insert=''
            if lo==hi:
                if k=='BACK_SPACE':lo=0 if ctrl else max(0,lo-1)
                else:hi=len(text) if ctrl else min(len(text),hi+1)
        elif not ctrl and e.unicode and e.unicode.isprintable():insert=e.unicode
        else:return True
        insert=''.join(ch for ch in insert[:256] if ch.isprintable())[:max(0,256-len(text)+hi-lo)]
        self.search=text[:lo]+insert+text[hi:]
        self.search_cursor=self.search_anchor=lo+len(insert)
        self.scroll=0
        self.reveal=False
        return True

    def adjust_layout(self,ctx,name,value,commit=True):
        low,high=self.cols.bounds(name)
        value=round(min(high,max(low,value)))
        setattr(self,name,value)
        if commit:layout_setting(ctx.preferences,name,value)
        self.area.tag_redraw()

    def resize_column(self,ctx,name,dx=None,commit=False):
        cols,prior=self.column_origin
        for key,old in prior.items():setattr(self,key,old)
        if dx is None or abs(dx)<2:return
        dx=round(dx)
        # Solve against the original pointer position, not the last
        # redraw. Compact and full layouts have different minimums.
        target=cols.dividers[name]+dx
        panel=cols.panel
        limit=panel+cols.grow
        for key,shown in cols.current.items():
            if key!=name and shown:setattr(self,key,shown)
        while True:
            layout=LayerColumns(panel,self)
            low,high=layout.bounds(name)
            origin=layout.parent if name=='matte_width' else panel
            wanted=target if name=='value_column' else origin-target
            setattr(self,name,round(max(low,min(high,wanted))))
            actual=LayerColumns(panel,self).dividers[name]
            # Push later columns and the timeline only after exhausting
            # adjacent room. Each pass consumes at least one UI unit.
            if dx<0 or target-actual<1 or panel>=limit:break
            panel=min(limit,panel+int(target-actual))
        if panel!=cols.panel:self.panel_width=round(panel)
        # Preserve automatic sizes and preferences hidden by a clamp
        # whenever restoring them leaves the visible layout unchanged.
        result=LayerColumns(panel,self).current
        for key,original in prior.items():
            if key==name or key=='panel_width' or getattr(self,key)==original:continue
            pinned=getattr(self,key)
            setattr(self,key,original)
            if LayerColumns(panel,self).current!=result:setattr(self,key,pinned)
        if commit:
            for key,old in prior.items():
                new=getattr(self,key)
                if old!=new:layout_setting(ctx.preferences,'channel_width' if key=='panel_width' else key,new)

    def open_menu(self,draw,title='',position=None):
        popup=Popup(draw,bpy.context,title)
        interaction.prepare(self,bpy.context,popup.rows[0])
        if popup.rows[0]:
            self.popup=('bright',popup,*(position or getattr(self,'mouse',(30,self.H-10))))
            self.pop_hits=[]
            self.area.tag_redraw()
    def blur_menu(self,ctx):
        r=ctx.scene.render
        def draw(menu,context):
            def choice(label,cmd,on):
                menu.layout.operator('pm.command',text=label,icon='CHECKMARK' if on else 'NONE').cmd='blur:'+cmd
            choice('运动模糊','toggle',r.use_motion_blur)
            menu.layout.separator()
            for angle in (45,90,180,270,360):
                choice('快门角度    '+str(angle)+'°','angle:'+str(angle),abs(360*r.motion_blur_shutter-angle)<.01)
            menu.layout.separator()
            for pos,label in (('START','快门起点'),('CENTER','快门居中'),('END','快门终点')):
                choice(label,'position:'+pos,r.motion_blur_position==pos)
            if r.engine=='CYCLES':
                menu.layout.separator()
                for steps in (1,2,3,4):
                    choice('运动采样    '+str(2**steps+1),'steps:'+str(steps),False)
            elif r.engine=='BLENDER_EEVEE':
                menu.layout.separator()
                for steps in (1,2,4,8):
                    choice('时间步数    '+str(steps),'eevee:'+str(steps),context.scene.eevee.motion_blur_steps==steps)
        self.open_menu(draw,title='运动模糊')

    def blur_control(self,ctx,action):
        s=ctx.scene
        r=s.render
        kind,_,val=action.partition(':')
        if not s.is_editable:return self.say('场景不可编辑')
        if kind=='steps' and r.engine=='CYCLES' and val in ('1','2','3','4'):
            layers=[ctx.view_layer.objects.get(n) for n in (self.layers or [self.obj]) if n]
            targets=[o.cycles for o in layers if workflow.blur_editable(o) and not o.cycles.is_property_readonly('motion_steps')]
            if not targets:return self.say('请先选择可编辑的渲染图层')
            if all(c.motion_steps==int(val) for c in targets):return
            for c in targets:c.motion_steps=int(val)
        elif kind=='toggle':r.use_motion_blur=not r.use_motion_blur
        elif kind=='angle' and val in ('45','90','180','270','360'):
            if r.motion_blur_shutter==int(val)/360:return
            r.motion_blur_shutter=int(val)/360
        elif kind=='position' and val in ('START','CENTER','END'):
            if r.motion_blur_position==val:return
            r.motion_blur_position=val
        elif kind=='eevee' and r.engine=='BLENDER_EEVEE' and val in ('1','2','4','8'):
            if s.eevee.motion_blur_steps==int(val):return
            s.eevee.motion_blur_steps=int(val)
        else:return
        bpy.ops.ed.undo_push(message='PotatoKey · '+language.native('运动模糊'))
        self.redraw_views()
        if r.engine not in ('CYCLES','BLENDER_EEVEE'):self.say('已设置，使用 Cycles 或 EEVEE 渲染时生效')

    def layout_menu(self,ctx):
        def draw(menu,context):
            for n,label in ((18,'紧凑'),(20,'默认'),(24,'舒适'),(28,'宽松'),(32,'加宽'),(36,'最大')):
                icon='CHECKMARK' if self.row_height==n else 'NONE'
                menu.layout.operator('pm.command',text=f'{label}    {n}',icon=icon).cmd=f'height:{n}'
            menu.layout.separator()
            for n,label in ((0,'自动'),(32,'紧凑'),(46,'标准'),(64,'宽松')):
                icon='CHECKMARK' if self.value_pitch==n else 'NONE'
                menu.layout.operator('pm.command',text='数值间距    '+label,icon=icon).cmd=f'pitch:{n}'
            menu.layout.separator()
            menu.layout.operator('pm.command',text='标尺显示纯帧数',icon='CHECKMARK' if self.time_frames else 'NONE').cmd='toggle_frames'
            menu.layout.operator('pm.command',text='音频波形',icon='CHECKMARK' if self.show_wave else 'NONE').cmd='toggle_wave'
            auto_on=bool(layout_setting(ctx.preferences,'auto_open'))
            menu.layout.operator('pm.command',text='打开工程时自动启用',icon='CHECKMARK' if auto_on else 'NONE').cmd='toggle_auto_open'
            menu.layout.separator()
            menu.layout.operator('pm.command',text='重置行距和列宽',icon='LOOP_BACK').cmd='layout_reset'
        self.set_divider_cursor(False)
        self.open_menu(draw,title='行距和列宽')

    def park(self,scene=None):
        # Keep Blender's own playhead beyond the edge of its hidden view.
        s=scene or self.win.scene
        self.pan_to(max(workarea.comp(s)[1],s.frame_end,s.frame_current,s.frame_preview_end)+5000)

    def native_visible(self,scene):
        v=self.reg.view2d
        return v.region_to_view(-40,0)[0]<=scene.frame_current_final<=v.region_to_view(self.reg.width+40,0)[0]

    def pan_to(self,target):
        v=self.reg.view2d
        a=v.region_to_view(0,0)[0]
        b=v.region_to_view(self.reg.width,0)[0]
        dx=round((target-a)*(self.reg.width-1)/max(b-a,1e-6))
        with bpy.context.temp_override(window=self.win,area=self.area,region=self.reg):
            bpy.ops.view2d.pan(deltax=max(-2000000000,min(2000000000,dx)),deltay=0)
    def zoom(self,s):
        first,last=workarea.comp(s)
        span_len=max(1,last-first)
        pad=max(4,round(span_len*.03))
        self.left=first-pad
        self.length=max(12,span_len+pad*2+2)
    def accent(self):
        self.feedback_until=time.monotonic()+.19
        if not bpy.app.timers.is_registered(feedback_redraw):
            bpy.app.timers.register(feedback_redraw,first_interval=.016)

    def row_keys(self,scene,name,path,axis):
        now=scene.frame_current+scene.frame_subframe
        if path=='color':axis=3
        return [(name,path,fc.array_index,p.co.x) for fc in animated(scene.objects[name])
                if fc.data_path==path and (axis<0 or fc.array_index==axis)
                for p in fc.keyframe_points if abs(p.co.x-now)<.0001]

    def sweep_rows(self,scene,y):
        (_,_,rows),_,start=self.drag
        # Intersect the entire vertical stroke, even on a single fast motion
        # event. Returning over a row never toggles it off.
        lo,hi=sorted((start,y))
        for _,bottom,_,height,hit in self.hit:
            if hit[0]!='key_button' or bottom>hi or bottom+height<=lo:continue
            token=hit[1:]
            if token in rows:continue
            obj=scene.objects.get(token[0])
            if not obj:continue
            try:guard(obj)
            except ValueError:continue
            rows[token]=None

    def pick_at(self,x,y):
        hits=((a,(i+w/2-x)**2+(j+h/2-y)**2) for i,j,w,h,a in reversed(self.hit)
              if i<=x<i+w and j<=y<j+h)
        args,dist=next(hits,(None,None))
        if self.mode and args and (args[0]=='key' or args[0] in HANDLES):
            # Prefer the current track on a near tie. An exact hit always wins.
            focus=(self.obj,self.idx)
            def score(item,d):
                active=(item[1:3] if item[0]=='key' else item[2:4])==focus
                return d if d<=1 or active else (math.sqrt(d)+1.5)**2
            dist=score(args,dist)
            for other,distance in hits:
                if other[0]!='key' and other[0] not in HANDLES:continue
                distance=score(other,distance)
                if distance<dist:
                    args,dist=other,distance
        return args

    def set_divider_cursor(self,on,pointer=None):
        if on:pointer='MOVE_X'
        if self.divider_cursor==on and self.pointer==pointer:return
        try:
            if self.pointer:self.win.cursor_modal_restore()
            if pointer:self.win.cursor_modal_set(pointer)
            self.area.tag_redraw()
        except (RuntimeError,ReferenceError):pass
        self.pointer=pointer
        self.divider_cursor=on

    def clear_layer(self,ctx):
        self.obj=''
        self.layers.clear()
        self.clear_curves()
        self.key=0
        self.last_name_click=('',0.,0.,0.)
        if ctx.mode=='OBJECT':
            for ob in list(ctx.selected_objects):ob.select_set(False)
            ctx.view_layer.objects.active=None
            self.native_selection=self.selection_state(ctx)
        self.redraw_views()

    def solo_areas(self):
        for area in self.win.screen.areas:
            if area.type=='VIEW_3D':
                yield area,area.spaces.active

    def local_toggle(self,area):
        region=next(r for r in area.regions if r.type=='WINDOW')
        with bpy.context.temp_override(window=self.win,area=area,region=region):
            # No framing, cursor movement or separate undo entry.
            result=bpy.ops.view3d.localview('EXEC_DEFAULT',False,frame_selected=False)
            if 'FINISHED' not in result:raise RuntimeError('无法切换局部视图')

    def end_solo(self):
        states=self.solo_views
        self.solo_views={}
        self.solo.clear()
        self.solo_context=None
        if not states:return
        try:
            for area,space in self.solo_areas():
                state=states.get(space.as_pointer())
                if not state or not space.local_view or space.local_view.as_pointer()!=state[0]:continue
                try:
                    if state[1] is None:
                        self.local_toggle(area)
                    else:
                        for ob in self.win.view_layer.objects:
                            ob.local_view_set(space,ob.session_uid in state[1])
                    area.tag_redraw()
                except (ReferenceError,RuntimeError,TypeError):traceback.print_exc()
            self.area.tag_redraw()
        except (ReferenceError,RuntimeError):pass

    def check_solo(self,ctx):
        # The native slash shortcut may have ended our local view.
        if (self.solo_context!=(ctx.scene.session_uid,ctx.view_layer.name)
                or not any(space.local_view and self.solo_views.get(space.as_pointer(),(None,))[0]==space.local_view.as_pointer()
                           for _,space in self.solo_areas())):
            self.end_solo()
        elif self.solo.isdisjoint(self.layer_names) and not any(o.session_uid in self.solo for o in ctx.view_layer.objects):
            self.end_solo()

    def toggle_solo(self,ctx,name,exclusive):
        obj=ctx.view_layer.objects.get(name)
        if not obj:return
        group={ctx.view_layer.objects[n].session_uid for n in self.targets(ctx,name)}
        chosen={obj.session_uid} if exclusive else self.solo-group if obj.session_uid in self.solo else self.solo|group
        if not chosen:
            self.end_solo()
            return
        if ctx.mode!='OBJECT':
            self.report({'INFO'},'请在物体模式切换独显')
            return
        self.apply_solo(ctx,chosen)

    def apply_solo(self,ctx,chosen):
        try:
            layer=ctx.view_layer
            objects=list(layer.objects)
            chosen.intersection_update(o.session_uid for o in objects)
            if not chosen:
                self.end_solo()
                return
            self.solo_context=(ctx.scene.session_uid,layer.name)
            for area,space in self.solo_areas():
                token=space.as_pointer()
                if token not in self.solo_views:
                    if space.local_view:
                        # Borrow a user's local view without losing its membership.
                        before={o.session_uid for o in objects if o.local_view_get(space)}
                    else:
                        before=None
                        # Blender needs a selected seed to create a local view.
                        # Membership is assigned separately, so no active-object change.
                        seed=None
                        if not any(o.select_get() and o.visible_get(viewport=space) for o in objects):
                            seed=next((o for o in objects if not o.hide_select and o.visible_get(viewport=space)),None)
                            if not seed:raise RuntimeError('当前视口没有可见且可选的物体')
                            seed.select_set(True)
                        try:self.local_toggle(area)
                        finally:
                            if seed:seed.select_set(False)
                    self.solo_views[token]=(space.local_view.as_pointer(),before)
                if not space.local_view or space.local_view.as_pointer()!=self.solo_views[token][0]:continue
                for ob in objects:
                    enabled=ob.session_uid in chosen
                    if ob.local_view_get(space)!=enabled:ob.local_view_set(space,enabled)
                area.tag_redraw()
            if not self.solo_views:raise RuntimeError('当前工作区需要一个 3D 视口')
            self.solo=chosen
            self.area.tag_redraw()
        except (RuntimeError,ReferenceError,TypeError) as exc:
            self.end_solo()
            self.report({'WARNING'},str(exc))

    def stop(self):
        global runner
        self.seek_drag=self.play_preview=self.zoom_preview=self.zoom_seed=None
        if runner==self:
            spatial.cancel();spatial.picked=None
            if anchors.state:anchors.close()
        self.set_divider_cursor(False)
        if runner==self:
            self.end_auto_key()
            self.save_view()
            for handlers,fn in ((bpy.app.handlers.frame_change_post,playback_redraw),
                                (bpy.app.handlers.animation_playback_post,playback_end)):
                if fn in handlers:handlers.remove(fn)
            if bpy.app.timers.is_registered(probe_redraw):bpy.app.timers.unregister(probe_redraw)
            if bpy.app.timers.is_registered(fit_redraw):bpy.app.timers.unregister(fit_redraw)
            if bpy.app.timers.is_registered(finish_zoom):bpy.app.timers.unregister(finish_zoom)
            self.batches=None
            self.graph_cache=self.dot_batches=None
            cubic_samples.cache_clear()
            graph_columns.cache_clear()
        if runner==self and bpy.app.timers.is_registered(feedback_redraw):
            bpy.app.timers.unregister(feedback_redraw)
        self.rollback()
        self.end_solo()
        if self.handle:
            bpy.types.SpaceDopeSheetEditor.draw_handler_remove(self.handle,'WINDOW')
            self.handle=None
        if runner==self:runner=None
        if bpy.app.timers.is_registered(park_native):bpy.app.timers.unregister(park_native)
        try:
            if self.area.type=='DOPESHEET_EDITOR' and self.area.spaces.active==self.space:
                if self.area in list(self.win.screen.areas):
                    for _ in range(3):self.pan_to(self.origin)
                self.space.show_locked_time=self.locked_time
                self.space.dopesheet.show_expanded_summary=self.expanded_summary
                self.space.show_region_channels=self.channels
                self.space.show_region_ui=self.sidebar
            self.area.tag_redraw()
        except (RuntimeError,ReferenceError,TypeError):pass
    def cancel(self,ctx):self.stop()
    def save_view(self):
        # Do not attach a stale row to a new object reusing a deleted name.
        ids={name:uid for uid,name in self.layer_names.items()}
        rows={}
        for key in ('opened','extra','transform_closed','peek','pinned'):
            rows[key]={ids[n] for n in getattr(self,key) if n in ids}
        for key in ('axes','sections_closed'):
            rows[key]={(ids[n],*tail) for n,*tail in getattr(self,key) if n in ids}
        rows['filt']={ids[n]:v.copy() if isinstance(v,set) else v for n,v in self.filt.items() if n in ids}
        rows['fx_open']={(ids[n],p):v for (n,p),v in self.fx_open.items() if n in ids}
        rows['folds']=self.folds.copy()
        rows['isolated']=self.isolated
        rows['height_fixed']=self.height_fixed
        _view_cache[self.scene_id]=(self.left,self.length,self.scroll,self.mode,self.lastmode,
                                    self.only,self.lock_height,rows)

    def restore_view(self,scene):
        state=_view_cache.get(scene.session_uid)
        if state is None:return
        names={o.session_uid:o.name for o in scene.objects}
        self.left,self.length,self.scroll,self.mode,self.lastmode,self.only,self.lock_height,rows=state
        # An update can hand over a view saved by an older version.
        for key in ('opened','extra','transform_closed','peek','pinned'):
            setattr(self,key,{names[uid] for uid in rows.get(key,()) if uid in names})
        for key in ('axes','sections_closed'):
            setattr(self,key,{(names[uid],*tail) for uid,*tail in rows[key] if uid in names})
        self.filt={names[uid]:v.copy() if isinstance(v,set) else v for uid,v in rows['filt'].items() if uid in names}
        self.fx_open={(names[uid],p):v for (uid,p),v in rows.get('fx_open',{}).items() if uid in names}
        self.folds=dict(rows.get('folds',{}))
        self.isolated=rows.get('isolated',folders.ROOT)
        self.height_fixed=rows.get('height_fixed',False)
        self.reveal=False
        self.restore_scroll=True
        self.layer_names=names

    def say(self,text):
        self.notice=(time.monotonic()+1.8,text)
        self.area.tag_redraw()
        if not bpy.app.timers.is_registered(feedback_redraw):
            bpy.app.timers.register(feedback_redraw,first_interval=.05)

    def begin_auto_key(self,scene):
        self.auto_previous=scene.tool_settings.use_keyframe_insert_auto
        self.auto_manual=False
        if not self.auto_previous:
            scene.tool_settings.use_keyframe_insert_auto=True
            self.say('自动打帧已开启')

    def observe_auto_key(self,scene):
        if scene.session_uid==self.scene_id and not scene.tool_settings.use_keyframe_insert_auto:
            # A second manual click can turn it back on. Once touched, leave it alone.
            self.auto_manual=True

    def end_auto_key(self):
        scene=next((s for s in bpy.data.scenes if s.session_uid==self.scene_id),None)
        if scene and not self.auto_previous and not self.auto_manual and scene.tool_settings.use_keyframe_insert_auto:
            scene.tool_settings.use_keyframe_insert_auto=False

    def sync_scene(self,ctx):
        uid=ctx.scene.session_uid
        if uid==self.scene_id:return
        self.end_auto_key()
        self.save_view()
        self.scene_views[self.scene_id]=(self.editors,self.folded_expr)
        self.notice=None
        folders.adopt(ctx.scene)
        self.begin_auto_key(ctx.scene)
        self.comp_history=[n for n in self.comp_history if n!=self.scene_id]+[self.scene_id]
        parents=comps.parents(ctx.scene)
        self.comp_has_parent=bool(parents)
        if any(p.session_uid==self.scene_id for p in parents):
            self.comp_from[uid]=self.scene_id
        self.scene_id=uid
        self.hide_shy=uid in self.shy_scenes
        if not bpy.app.timers.is_registered(comps.sync_opacity):
            bpy.app.timers.register(comps.sync_opacity)
        self.zoom(ctx.scene)
        self.scroll=0
        self.opened,self.axes,self.extra,self.transform_closed,self.sections_closed=set(),set(),set(),set(),set()
        self.filt,self.search,self.only={},'',False
        self.folds,self.folder_cache,self.peek,self.pinned,self.childless={},{},set(),set(),set()
        self.fx_open,self.fx_more,self.fx_seen={},set(),{}
        self.isolated=folders.ROOT
        self.lock_height=None
        self.framing=graph_view.Framing()
        self.graph_solo=None
        self.batch_grips=False
        self.lastmode=2
        self.editors,self.folded_expr=self.scene_views.get(uid,({},set()))
        self.editors={k:v for k,v in self.editors.items() if ctx.scene.objects.get(k[0])}
        for ed in self.editors.values():ed.focus=ed.drag=False
        self.editor=next(iter(self.editors.values()),None)
        self.mode=0
        self.hit=[]
        self.layer_names={}
        self.last_name_click=('',0.,0.,0.)
        self.native_selection=self.popup=self.number_edit=None
        self.play_preview=self.zoom_preview=self.zoom_seed=None
        self.drag=self.seek_drag=self.key_drag=self.handle_drag=self.adjustment=self.live=None
        self.hot=self.speed_view=self.value_view=self.box_preview=None
        self.box_original=self.tag_selection=None
        self.tag_hits=[]
        self.scene_hits=[]
        self.focus_layers([])
        self.reveal=True
        self.restore_scroll=False
        self.renaming=self.drag_warning=None
        self.tip_due=0.
        self.restore_view(ctx.scene)
    gutter=0
    layer_count=page_count=0
    def begin_navigation(self,rows_only=False):
        if not self.zoom_preview or not self.zoom_preview.active(self):
            self.zoom_preview=self.zoom_seed or NavigationPreview()
            self.zoom_seed=None
        self.zoom_preview.rows_only=rows_only
        self.play_preview=None
        self.zoom_preview.until=time.monotonic()+.22
        if not bpy.app.timers.is_registered(finish_zoom):
            bpy.app.timers.register(finish_zoom,first_interval=.22)

    def stretch_time(self,left,length,x,by):
        """That much longer than at the start of the drag. The frame under x stays there."""
        self.length=min(200000,max(1 if self.mode else 6,length/by))
        self.left=left+(x-self.L)*(length-self.length)/max(1,self.R-self.L)

    def scroll_thumb(self):
        """Bottom and height of the layer scrollbar thumb."""
        _,low,_,high=self.bounds
        room=high-low-4
        size=min(room,max(28,room*self.page_count/max(1,self.layer_count)))
        hidden=max(1,self.layer_count-self.page_count)
        return high-2-size-(room-size)*min(1,self.scroll/hidden),size
    def scroll_to(self,bottom):
        _,low,_,high=self.bounds
        size=self.scroll_thumb()[1]
        room=high-low-4-size
        hidden=max(0,self.layer_count-self.page_count)
        self.scroll=round(hidden*max(0,min(1,(high-2-size-bottom)/room))) if room>0 else 0
    def paint(self):
        ctx=bpy.context
        if ctx.area!=self.area or ctx.region!=self.reg:return
        try:
            self.pad=max([r.x+r.width-self.reg.x for r in self.area.regions if r.type=='TOOLS' and r.width>1]+[0])
            self.width=min([r.x-self.reg.x for r in self.area.regions if r.type=='UI' and r.width>1]+[self.reg.width])-self.pad
            with gpu.matrix.push_pop():
                gpu.matrix.translate((self.pad,0,0))
                gutter=self.gutter
                width=self.width
                self.render(ctx)
                if self.gutter!=gutter:
                    # The scrollbar just appeared or went away: lay out once more.
                    self.width=width
                    self.render(ctx)
                self.failures.pop('paint',None)
            if self.mode:
                # A property change can release a manual height after header draw.
                enabled=self.smart_enabled()
                if enabled!=self.fit_button:
                    self.fit_button=enabled
                    if not bpy.app.timers.is_registered(feedback_redraw):
                        bpy.app.timers.register(feedback_redraw,first_interval=.01)
            # View All, a view synced from another editor or a longer scene can bring it back.
            if self.native_visible(ctx.scene) and not bpy.app.timers.is_registered(park_native):
                bpy.app.timers.register(park_native,first_interval=0)
        except Exception:
            self.recover(ctx,'paint')
    def playback_preview(self,ctx):
        # Use Blender's current frame at every draw. Never install a second
        # clock, move the playhead or change the scene's playback sync mode.
        if (not ctx.screen.is_animation_playing or self.drag or self.seek_drag or self.key_drag
                or self.handle_drag or self.undone or self.popup or self.editors or self.number_edit
                or self.renaming or self.naming or self.toolbox.drag or self.viewport_click):
            self.play_preview=None
        elif not self.play_preview:
            self.play_preview=PlaybackPreview()
        return self.play_preview

    def render(self,ctx):
        self.sync_scene(ctx)
        s=ctx.scene
        key_move=self.key_drag if isinstance(self.key_drag,(KeyDrag,SpeedDrag)) else None
        scrub=self.seek_drag
        # Blender sometimes requests another paint for the very same
        # frame_set. Keep it inside this press, even without a new event.
        if scrub and (scrub.frame!=(s.frame_current,s.frame_subframe) or self.undone or self.popup
                      or self.editors or ctx.screen.is_animation_playing):
            scrub.clear()
            scrub=None
        nav=self.zoom_preview
        if nav and (not nav.active(self) or self.undone or self.popup or self.editors or self.number_edit
                     or self.renaming or self.naming or self.toolbox.drag or self.viewport_click or self.seek_drag):
            self.zoom_preview=nav=None
        # Project the ruler, keys and hits at the current time range on every
        # pan or zoom. Only reuse a whole plot for layer-only scrolling.
        live_preview=nav or self.playback_preview(ctx)
        if live_preview:scrub=live_preview
        handle=self.handle_drag or key_move or scrub
        if handle and getattr(handle,'repaint',False) and getattr(handle,'palette',None):
            palette.update(handle.palette)
            unit=self.unit=ui_scale(ctx)
        else:
            unit=self.unit=theme(ctx,bool(self.mode))
            if handle:handle.palette=palette.copy()
        style=ctx.preferences.themes[0]
        corner=min(3.,style.user_interface.wcol_regular.roundness*6)
        self.full=self.width/unit
        self.width=self.full-self.toolbox.reserve(ctx,self.full-self.gutter,self.reg.height/unit-RULER_HEIGHT)
        W=self.width
        H=self.H=self.reg.height/unit
        L=self.L=fit_width(self.panel_width,W)
        cols=self.cols=LayerColumns(L,self)
        # The sidebar's panels float. Between and under them the timeline runs on at the
        # same scale: R and span are what is drawn, self.R stays the edge the scale is based on.
        R=self.R=W-self.gutter
        span_=self.length
        if W<self.full and R>L:
            W=self.full
            R=W-self.gutter
            span_*=(R-L)/(self.R-L)
        self.far=R
        self.hit=[]
        if self.number_edit:self.number_edit.rect=None
        if not hasattr(self,'shape_gpu'):self.shape_gpu=ui_shape_batch()
        shape_shader,quad=self.shape_gpu
        projection=gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix()
        if not getattr(self,'batches',None):self.batches=ui_batches()
        sh,pen,rect_batch,line_batch,tick_batch=self.batches
        viewport=gpu.state.viewport_get()[2:]
        mouse_x,mouse_y=getattr(self,'mouse',(-100,-100))
        # Rows under the sidebar or its arrow do not react to the pointer.
        if self.toolbox.inside(mouse_x,mouse_y):mouse_x=mouse_y=-100
        hot=self.hot if not self.drag and not self.popup else None
        action=self.drag[0] if self.drag else ()
        phase=max(0.,min(1.,(self.feedback_until-time.monotonic())/.19))
        pulse=phase*phase
        def hover(cx,cy,w=18,h=18):
            return not self.popup and abs(mouse_x-cx)<w/2 and abs(mouse_y-cy)<h/2
        def stamp(cx,cy,w,h,r,col,border=0,edge=None,kind=(0,0)):
            if w<=0 or h<=0:return
            prev=gpu.state.blend_get()
            try:
                gpu.state.blend_set('ALPHA')
                shape_shader.bind()
                shape_shader.uniform_float('mvp',projection)
                shape_shader.uniform_float('rect',(cx*unit,cy*unit,w*unit/2,h*unit/2))
                shape_shader.uniform_float('style',(min(w/2,h/2,r)*unit,border*unit,*kind))
                shape_shader.uniform_float('fillCol',rgb(col))
                shape_shader.uniform_float('edgeCol',rgb(edge or col))
                quad.draw(shape_shader)
            finally:gpu.state.blend_set(prev)
        tick_rects=None
        def box(x,y,w,h,col):
            if w<=0 or h<=0:return
            x,y,w,h=round(x*unit),round(y*unit),round((x+w)*unit)-round(x*unit),round((y+h)*unit)-round(y*unit)
            if tick_rects is not None:
                tick_rects.setdefault(col,[]).append((x,y,w,h))
                return
            b=rect_batch(x,y,w,h)
            sh.bind()
            sh.uniform_float('color',rgb(col))
            b.draw(sh)
        def line(points,col,width=1.15):
            smooth_line(points,col,width)
        def smooth_line(points,col,width):
            stroke_batch(line_batch(tuple(points),unit),col,width)
        def stroke_batch(batch,col,width):
            shader=pen
            old=gpu.state.blend_get()
            try:
                gpu.state.blend_set('ALPHA')
                shader.bind()
                shader.uniform_float('viewportSize',viewport)
                shader.uniform_float('lineWidth',max(1.2,width*unit))
                shader.uniform_bool('lineSmooth',(True,))
                shader.uniform_float('color',rgb(col))
                batch.draw(shader)
            finally:gpu.state.blend_set(old)
        def dot(cx,cy,r,col):
            stamp(cx,cy,r*2,r*2,r,col)
        def arc(cx,cy,r,a=0,b=math.tau,n=24):
            return [(cx+r*math.cos(a+(b-a)*j/n),cy+r*math.sin(a+(b-a)*j/n)) for j in range(n+1)]
        def ring(cx,cy,r,col):
            line(arc(cx,cy,r),col,1.15)
        def stopwatch(cx,cy,on):
            ink='timeline_selected' if on else 'muted'
            if hover(cx,cy):ink=FG
            ring(cx,cy-1,4.65,ink)
            line([(cx-2,cy+5.65),(cx+2,cy+5.65)],ink,1.45)
            line([(cx,cy+4),(cx,cy+5.5)],ink)
            line([(cx+3.1,cy+2.4),(cx+4.6,cy+4.15)],ink,1.35)
            line([(cx,cy-1),(cx+1.6,cy+1.65)],ink,1.35)
            dot(cx,cy-1,1.05,ink)
        locale=language.current(ctx)
        potato=locale=='SPUD'
        translate=language.english if locale=='EN' else str
        def layer_icon(index,x,y,heading=False,dim=False,size=None,ink=None):
            if not hasattr(self,'icons_gpu'):self.icons_gpu=layer_icons_gpu()
            shader,batch,texture=self.icons_gpu
            side=round((size if size is not None else 14 if heading else 15 if cols.full else 13)*unit)
            prev=gpu.state.blend_get()
            try:
                gpu.state.blend_set('ALPHA')
                shader.bind()
                shader.uniform_float('mvp',projection)
                shader.uniform_float('rect',(round(x*unit-side/2)+side/2,round(y*unit-side/2)+side/2,side/2,index))
                tint=ink or (FG if index==4 else 'layer_text')
                shader.uniform_float('tint',fade(tint,.72 if dim else .85 if heading else 1.))
                shader.uniform_sampler('atlas',texture)
                batch.draw(shader)
            finally:gpu.state.blend_set(prev)
        def txt(x,y,v,col=FG,size=14,limit=0,*,literal=False):
            if potato and v:
                side=min(15,limit) if limit else 15
                if side>0:layer_icon(4,x+side/2,y+4.5,size=side)
                return
            if not literal:v=translate(v)
            blf.size(font,round(11*unit))
            if limit:
                while v and blf.dimensions(font,v)[0]>limit*unit:v=v[:-1]
            blf.color(font,*rgb(col))
            blf.position(font,round(x*unit),round(y*unit),0)
            blf.draw(font,v)
        self.name_at={}         # Where the names are, by the layer's or the folder's uid
        hits=self.hit
        def hit(x,y,w,h,*args):hits.append((x,y,w,h,args))
        def rounded(x,y,w,h,col,r=3):
            stamp(x+w/2,y+h/2,w,h,r,col)
        def centered(cx,cy,label,col,size=13):
            blf.size(font,round(11*unit))
            label=translate(label)
            width=15 if potato else blf.dimensions(font,label)[0]/unit
            txt(cx-width/2,cy-4.5,label,col,size,literal=True)
        def whip(cx,cy,col):
            dot(cx,cy,1.35,col)
            spiral=[]
            for index in range(49):
                angle=index*.157-1
                radius=2.6+index*.077
                spiral.append((cx+radius*math.cos(angle),cy+radius*math.sin(angle)))
            line(spiral,col,1.24)
        origin_frame=self.left
        def X(t):return L+(t-origin_frame)*(R-L)/span_
        box(0,0,W,H,BG)
        box(0,0,L,H,SIDE)
        if H<68 or self.width<460 or (self.mode and H<=160):
            txt(10,max(3,H/2-5),'请拖动分隔线扩大时间线',FG,13)
            return
        t=s.frame_current
        fps=s.render.fps/s.render.fps_base
        top=H-RULER_HEIGHT
        sounds=timeline_media.strips(s) if self.show_wave and not self.mode and H>125 else []
        bottom=(22 if s.timeline_markers else 0)+(26 if sounds else 0)
        rate=max(1,round(fps))
        box(0,top,W,RULER_HEIGHT,'ruler')
        box(0,top,W,1,'edge')
        clock=f'{t}f' if self.time_frames else time_label(t,rate,True)
        # Keep the title strip aligned with the work area and the first row.
        rh=min(self.row_height,max(18,top-bottom))
        self.column_x=cols.parent
        px=cols.parent+11
        width=cols.parent_size
        sy=top+32
        blf.size(font,round(11*unit))
        cw=min(110,blf.dimensions(font,clock)[0]/unit+14)
        sx=cw
        right=L-(55 if L>=270 else 40)
        txt(7,sy-4.5,clock,FG if hot==('clock',) else 'property',13,cw-10)
        hit(2,sy-11,cw-4,22,'clock')
        stats=f'{time_label(t,rate,True)}  ·  {round(fps,3):g} fps' if self.time_frames else '%d f  ·  %g fps'%(t,round(fps,3))
        sw=blf.dimensions(font,stats)[0]/unit+10
        if right-sx-sw>=122:
            txt(sx,sy-4.5,stats,'muted',12)
            sx+=sw
        stamp((right+sx)/2,sy,right-sx,19,4,'well',1,'seam')
        ink='search_text'
        ring(sx+10,sy+1,4,ink)
        line([(sx+13,sy-2),(sx+17,sy-6)],ink,1.4)
        hit(sx,sy-11,right-sx,22,'search')
        tx=sx+21
        avail=right-tx-(21 if self.search else 4)
        txt(tx,sy-4.5,self.search or '搜索图层',ink,13,avail,literal=bool(self.search))
        if self.search:
            for dy in (-3,3):line([(right-13,sy-dy),(right-7,sy+dy)],ink,1.3)
            hit(right-19,sy-10,19,20,'clear')
        adjusting=action and action[0]=='row_height'
        rc=(right+L-2)/2
        rounded(right+4,sy-9,L-right-10,18,'focus' if adjusting else 'hover' if hot==('row_height',) else 'field',3)
        centered(rc,sy,('行距 ' if L>=270 else '↕ ')+str(self.row_height),FG if adjusting or hot==('row_height',) else 'field_text',12)
        hit(right+1,sy-11,L-right-6,22,'row_height')
        hit(L,top,R-L,RULER_HEIGHT,'seek')
        a,b=s.frame_start,s.frame_end
        if action and action[0] in ('work_in','work_out','work_move'):a,b=self.work_preview
        box(L,0,min(R,X(a))-L,top,'outside')
        box(max(L,X(b+1)),0,R-max(L,X(b+1)),top,'outside')
        rail=top+20
        box(L,top+1,R-L,19,'rail')
        lo,hi=max(L,X(a)),min(R,X(b+1))
        if hi>lo:
            box(lo,top+3,hi-lo,15,'workbar')
            hit(lo,top+1,hi-lo,19,'work_move',a,b)
            for op,pos in [('work_in',X(a)),('work_out',X(b+1))]:
                if not L<=pos<R:continue
                cap=pos if op=='work_in' else pos-5
                if L<=cap<=R-5:
                    rounded(cap,top+2,5,17,'guide' if hot and hot[0]==op else 'head',1.8)
                    hit(cap-2,top+1,9,17,op,a,b)
        box(L,rail,R-L,1,'edge')
        # A point, handle or playhead drag keeps the time grid fixed. Reuse the GPU batches
        # and label positions, including at high zoom with hundreds of ticks.
        frames=self.time_frames
        grid_key=(origin_frame,span_,L,R,top,unit,rate,frames,font)
        grid=getattr(handle,'time_grid',None) if handle and getattr(handle,'repaint',False) else None
        if grid and grid[0]==grid_key:
            _,labels,batches=grid
        else:
            labels=[]
            tick_rects={}
            end_label=L+6
            for fr,label in time_ticks(origin_frame,span_,R-L,rate,frames=frames):
                x=X(fr)
                if x<L or x>=R:continue
                if label:
                    box(x,0,1/unit,top,'grid')
                    box(x,rail+1,1/unit,6 if (frames or fr%rate==0) else 4,DIM)
                    blf.size(font,round(11*unit))
                    size=blf.dimensions(font,label)[0]/unit
                    tx=max(L+8,x-size/2)
                    # Reserve the zero-second label when a narrow preroll is visible.
                    reserve_zero=not frames and fr<0 and L<=X(0)<R and tx+size+6>X(0)-23
                    if not reserve_zero and tx>=end_label and tx+size<R-2:
                        labels.append((tx,label,FG if (frames or fr%rate==0) else DIM))
                        end_label=tx+size+5
                else:
                    box(x,rail+1,1/unit,2.5,'muted')
                    if (R-L)/span_>=15:box(x,0,1/unit,top,'minor')
            batches=[(ink,tick_batch(tuple(rects))) for ink,rects in tick_rects.items()]
            tick_rects=None
            if handle:handle.time_grid=grid_key,labels,batches
        for tx,label,ink in labels:txt(tx,rail+9,label,ink,12)
        def draw_grid():
            for ink,batch in batches:
                sh.bind()
                sh.uniform_float('color',rgb(ink))
                batch.draw(sh)
        draw_grid()
        self.scene_hits=[]
        if bottom:
            box(L,0,R-L,bottom,'ruler')
            if sounds:
                txt(10,bottom-17,'音频波形',DIM,12)
                line([(L,bottom-13),(R,bottom-13)],DIM,.5)
                points=timeline_media.waveform(sounds,fps,self.left,span_,L,R,bottom-13,unit)
                if points:
                    sh.bind()
                    sh.uniform_float('color',rgb('number_ink'))
                    batch_for_shader(sh,'LINES',{'pos':points}).draw(sh)
            end=R
            for marker in sorted(s.timeline_markers,key=lambda m:m.frame,reverse=True):
                x=X(marker.frame)
                if L<=x<R:
                    blf.size(font,round(11*unit))
                    right=min(end,x+10+blf.dimensions(font,marker.name)[0]/unit)
                    token=(0,marker.frame,marker.as_pointer())
                    if self.tag_selection and token in self.tag_selection:
                        box(x,1,right-x,20,'name_focus')
                    box(x,4,2,13,ORANGE)
                    if right>x+6:txt(x+6,6,marker.name,DIM,12,right-x-6,literal=True)
                    self.scene_hits.append((x,right,token))
                    end=x
        # At frame-level zoom the playhead marks the start of the frame.
        if not self.mode and (R-L)/span_>=4:
            left_px=max(L,X(t))
            right_px=min(R,X(t+1))
            if right_px>left_px:
                stamp((left_px+right_px)/2,(top+bottom)/2,right_px-left_px,top-bottom,0,fade(FG,.105))
        self.dots=[]
        if self.speed_picks and not self.key_drag:
            if self.mode!=2:self.speed_picks.clear()
            else:
                for ident in self.speed_picks.keys()-self.marked:del self.speed_picks[ident]
        self.bounds=(L,bottom,R,top)
        self._segments=[]
        tooltip=None
        overflow=None
        cursor_gaps=[]
        def hint(x,y,label,minimum=L):
            blf.size(font,round(11*unit))
            width=blf.dimensions(font,translate(label))[0]/unit+20
            tx=x+14 if x+width+18<R else x-width-14
            ty=y+15 if y+40<top else y-37
            return max(minimum+4,tx),max(bottom+3,min(ty,top-24)),width,label
        def guides(x,y=None):
            if not L<=x<=R:return
            ink='gold' if action and (self.snap_target is not None or self.snap_row is not None) else 'guide'
            line([(x,bottom),(x,top)],fade(ink,.68),.86)
            if y is not None and bottom<y<top:
                line([(L,y),(R,y)],fade(ink,.4),.83)
            rounded(x-2.5,top-3,5,3,ink,1)
        def field(x,y,w,name,path,a):
            if action==('value',name,path,a):
                stamp(x+w/2,y+13,w,17,3,'focus',1.,'guide')
            elif hot==('value',name,path,a):
                stamp(x+w/2,y+13,w,17,3,'hover',.85,'muted')
        def scale_chain(x,y,linked,over):
            if over:stamp(x,y,17,13,3,fade('field_text',.08),1/unit,'guide')
            ink='layer_text' if linked else 'muted'
            # C-shaped links with rounded ends, readable at a small UI scale.
            def stroke(points):
                line(points,ink,1.4)
                for pt in (points[0],points[-1]):dot(*pt,.7,ink)
            for side in (-1,1):
                edge=x+side*(1.2 if linked else 2.6)
                mid=y if linked else y-side*.8
                bend=x+side*3.55
                arc_pts=arc(bend,mid,2.55,-math.pi/2,(side-.5)*math.pi,12)
                stroke([(edge,mid-2.55),*arc_pts,(edge,mid+2.55)])
            if linked:stroke([(x-3,y),(x+3,y)])
            else:stroke([(x-1.3,y-3.4),(x+1.3,y+3.4)])
        def draw_number_edit(edit,x,y,cell):
            blf.size(font,round(11*unit))
            text=edit.text
            def measure(a,b):return blf.dimensions(font,text[a:b])[0]/unit
            room=cols.available-(18 if edit.token[2] in SCALE_LINKS else 0)
            width=min(room,max(min(58,cell-2),measure(0,len(text))+10,46))
            if edit.token[0]=='name':width=max(35,cell)
            else:x=min(x,cols.keys-2-width)
            cy=y+13
            edit.rect=(x,cy-9,width,18)
            stamp(x+width/2,cy,width,18,3,'well',1,'warning' if edit.invalid else 'guide')
            start=min(edit.start,edit.cursor)
            while start<edit.cursor and measure(start,edit.cursor)>width-10:start+=1
            while start and measure(start-1,len(text))<=width-10:start-=1
            end=start
            positions=[x+5]
            while end<len(text) and measure(start,end+1)<=width-10:
                end+=1
                positions.append(x+5+measure(start,end))
            edit.positions=positions
            edit.start=start
            cursor=positions[edit.cursor-start]
            anchor=positions[max(0,min(edit.anchor,end)-start)]
            if cursor!=anchor:box(min(cursor,anchor),cy-7,abs(cursor-anchor),14,'layer')
            txt(x+5,cy-4.5,text[start:end],'search_text',13,literal=True)
            box(cursor,cy-6.5,1,13,'search_text')

        def property_highlight(start,end,lit):
            # Only the label cell takes the selection background. Keep the
            # stopwatch, axis controls, scale link and numeric fields separate.
            left=start-3
            if lit:
                box(left,ry+1,end-left,rh-2,'property_focus')
            elif left<=mouse_x<end and ry<=mouse_y<ry+rh and not self.drag and not self.popup:
                box(left,ry+1,end-left,rh-2,'hotrow')

        def property_whip(token,cy,owner,path,arrow_x):
            xx=cols.parent+11 if cols.full else L-14
            fc=fx.state(owner,path,token[2])
            opened=not self.mode and any(v.matches(token) for v in self.editors.values())
            if fc or opened or token in self.folded_expr:
                x=max(6,arrow_x)
                active_arrow=hot==('expr_fold',*token)
                line([(x-4,cy+2),(x,cy-2),(x+4,cy+2)] if opened else [(x-2,cy+4),(x+2,cy),(x-2,cy-4)],FG if active_arrow else DIM,1.35)
                hit(x-7,ry,13,rh,'expr_fold',*token)
            item=('expr',*token)
            col='gold' if action==item else FG if hot==item else 'value_ink' if fc and not fc.mute else 'muted'
            dot(xx,cy,1.25,col)
            line([(xx+u,cy+v) for u,v in fx.SPIRAL],col,1.16)
            hit(xx-10,ry,20,rh,*item)
            if fc and L-xx>37:
                txt(xx+11,cy-4.5,fx.label(fc),col,11.5,L-xx-16)
                hit(xx+10,ry,L-xx-15,rh,*item)

        def property_row(obj,path,label,axes,channels,y,axis=-1):
            # One label, number run and navigation cluster per logical property.
            name=obj.name
            split=axis>=0
            token=(name,path,axis)
            selected=token in property_selection or (name==self.obj and self.prop==path and
                       (not split or self.axis==axis))
            marked=token in selected_channels if split else (name,path) in selected_props
            cy=y+13
            if split:
                if axis==0:box(0,ry+rh-1,L,1/unit,'seam')
                if axis==len(axes)-1:box(0,ry,L,1/unit,'seam')
            # Keep the three time controls aligned between combined and split rows.
            spacing=cols.spacing
            cx=cols.keys+1.5*spacing
            nested=path.startswith('delta_') and not self.filt.get(name)
            label_x=cols.delta_label if nested else cols.label
            if nested:label=label.removeprefix('增量')
            left=label_x-27
            property_highlight(label_x,cols.value,selected or marked)
            hit(left-10,ry,20,rh,'insert',*token)
            start=label_x
            if can_split(path):
                op='join' if split else 'split'
                ink=FG if hot==(op,name,path) else 'muted'
                gx=left+17
                line([(gx-5,cy+5),(gx-5,cy-5),(gx+6,cy-5)],ink,1.)
                line([(gx-4,cy-2),(gx-1,cy+2),(gx+2,cy),(gx+5,cy+4)],ink,1.2)
                hit(left+10,ry,17,rh,op,name,path)
            tint=FG if selected or marked or hot==('group',name,path,*([axis] if split else [])) else DIM
            if split:
                letter=axes[axis]
                ink='text_'+AXIS_INK[letter]
                txt(start,y+8,letter,ink,13)
                start+=13
            offset=cols.start
            group_end=offset
            if path in SCALE_LINKS:
                group_end-=2
                button=('scale_link',name,path)
                scale_chain(offset+8,cy,scale_linked(obj,path),hot==button)
                hit(group_end,ry,20,rh,*button)
                offset+=18
            if locale=='EN' and group_end-start<50:
                label={'位置':'Pos','旋转':'Rot','缩放':'Scl','不透明度':'Alpha'}.get(label,label)
            if self.mode and (name,path) in self.curve_inks:box(start-4,ry+5,2,rh-11,self.curve_inks[name,path])
            txt(start,y+8,label,tint,13,group_end-start-1)
            hit(label_x-1,ry,group_end-label_x+1,rh,'group',name,path,*([axis] if split else []))
            indices=[axis] if split else [3] if path=='color' else range(len(axes))
            count=len(indices)
            numbers=[]
            blf.size(font,round(11*unit))
            for index,a in enumerate(indices):
                mult=factor(path,a)
                val=(self.pending if action==('value',name,path,a) else getattr(obj,path)[a])*mult
                last=index==count-1
                suffix='°' if mult>1 and mult!=100 else ''
                if mult==100 and last:suffix='%'
                if not last:suffix+=','
                number=display_number(val)
                digits=blf.dimensions(font,number)[0]/unit
                natural=digits+blf.dimensions(font,suffix)[0]/unit
                numbers.append((number,suffix,digits,natural))
            # Borrow slack from shorter components before dropping any unit.
            # The same boundaries drive the glyphs, hit boxes and inline edit.
            widths=[max(18,math.ceil(natural)+2) for *_,natural in numbers]
            positions=[offset]
            end=cols.keys-2
            fits=sum(widths)<=end-offset
            for j in range(1,count):
                edge=positions[-1]+max(widths[j-1],cols.pitch)
                if fits:edge=min(end-sum(widths[j:]),edge)
                else:edge=offset+j*(end-offset)/count
                positions.append(edge)
            positions.append(end)
            edit=self.number_edit
            editing_row=edit and edit.token[1:3]==(name,path) and edit.token[3] in indices
            if editing_row:
                pos=indices.index(edit.token[3])
                ex=positions[pos]
                draw_number_edit(edit,ex,y,positions[pos+1]-ex)
                # Keep the other components visible around a longer edit field.
                left,_,width,_=edit.rect
                right=left+width
                if left-offset>=pos*18 and cols.keys-2-right>=(count-pos-1)*18:
                    positions=[offset+j*(left-offset)/pos for j in range(pos)]+[left,right]
                    positions.extend(right+j*(cols.keys-2-right)/(count-pos-1) for j in range(1,count-pos))
            for index,a in enumerate(indices):
                x=positions[index]
                cell=positions[index+1]-x
                number,suffix,digits,natural=numbers[index]
                if natural>cell-2 or (editing_row and index+1==pos):
                    suffix=''
                    natural=digits
                if natural>cell-2:
                    number='…'
                    natural=blf.dimensions(font,number)[0]/unit
                w=min(cell,max(18,natural+6))
                if not editing_row or x+w<=edit.rect[0]+.01 or x>=edit.rect[0]+edit.rect[2]-.01:
                    field(x,y,w,name,path,a)
                    ink='number_ink'
                    if self.mode and (name,path,a) in self.graph_scope and len(axes)>1 and (name,path) in self.axes:
                        ink='text_'+AXIS_INK[axes[a]]
                    if (fx.state(obj,path,a) and not fx.state(obj,path,a).mute) or (any(not ed.muted and ed.token[:2]==(name,path) and ed.token[2] in (-1,a) for ed in self.editors.values())):ink='driven'
                    if hot==('value',name,path,a):ink=FG
                    txt(x+2,y+8,number,ink,13)
                    if fx.blocked(obj,path,a):
                        box(x+2,ry+2,max(6,digits),1.2/unit,'driven')
                    if suffix and not potato:txt(x+2+digits,y+8,suffix,DIM,13,literal=True)
                hit(x,ry,w,rh,'value',name,path,a)
                if cell>w:hit(x+w,ry,cell-w,rh,'property_space',*token)
            current=s.frame_current+s.frame_subframe
            here,before,after=key_indicators(channels,current)
            # Both controls indicate a key on this frame, independently of other frames.
            stopwatch(label_x-27,cy,here)
            for direction,op,enabled in ((-1,'earlier',before),(1,'later',after)):
                x=cx+direction*spacing
                ink=FG if hover(x,cy,spacing) else DIM if enabled else 'tick'
                line([(x-2*direction,cy-4),(x+2*direction,cy),(x-2*direction,cy+4)],ink,1.3)
                hit(x-spacing/2,ry,spacing,rh,op,*token)
            if action and action[0]=='sweep' and token in action[2] and not here:
                # Live preview only. Escape never needs to rebuild curves or materials.
                here=True
                px=X(current)
                if not self.mode and L+5<px<R-5:
                    timeline_key(px,cy,'timeline_selected')
                    cursor_gaps.append((cy-7,cy+7))
            ink='timeline_selected' if here else FG if hover(cx,cy,spacing) else DIM
            if here:timeline_key(cx,cy,ink)
            else:line([(cx-4.7,cy),(cx,cy+4.7),(cx+4.7,cy),(cx,cy-4.7),(cx-4.7,cy)],ink,1.3)
            hit(cx-spacing/2,ry,spacing,rh,'key_button',*token)
            property_whip(token,cy,obj,path,label_x-42)

        glyphs={'normal':(1,1),'ease':(2,2),'in':(2,1),'out':(1,2),
                'round':(3,0),'round_in':(3,1),'round_out':(3,2)}
        key_size=max(10,round(9.4*unit))/unit
        def timeline_key(x,y,col,kind='normal'):
            # Align the outer edges to physical pixels on fractional DPI scales.
            half=key_size*unit*.5
            x=(round(x*unit-half)+half)/unit
            y=(round(y*unit-half)+half)/unit
            if kind=='hold':stamp(x,y,key_size*.86,key_size*.86,.85,col)
            else:stamp(x,y,key_size,key_size,0,col,kind=glyphs[kind])
        # Column names use the same centers and bounds as the layer controls.
        hy=top+10
        box(0,top+1,L,18,'rail')
        box(0,top+19,L,1/unit,'seam')
        hit(0,top,L,20,'columns')
        # Switches, label, index, name, values, keys and parent.
        eye,solo,lock,shy=(20,33,46,60) if cols.full else (18,30,42,55)
        switches=cols.name-21
        blur_x=switches+7
        blur_master=s.render.use_motion_blur
        def blur_icon(cy,enabled,col):
            # Three overlapping exposures with the leading disc in focus.
            for dx,alpha in ((-3,.35),(0,.62),(3,1.)):
                ink=fade(col,alpha)
                if enabled:dot(blur_x+dx,cy,3.35,ink)
                else:
                    line([(blur_x+dx+3.15*math.cos(i*math.pi/6),cy+3.15*math.sin(i*math.pi/6)) for i in range(13)],ink,1)
        fold=cols.name+2
        # Inside a layer's row, from its tree position: arrow, color, number, icon, name.
        tag_at_x,serial_at=17,27
        blf.size(font,round(11*unit))
        serial_size=blf.dimensions(font,'0'*len(str(len(s.objects))))[0]/unit+5 if cols.serial else -4
        lead=serial_at+serial_size-10
        def shy_icon(cy,on,header=False):
            col='guide' if on else DIM if header else 'muted'
            # Peeking head above a ledge. Marked layers duck behind it.
            h=cy+(-3 if on and not header else 1)
            line([(shy-6,cy-3),(shy+6,cy-3)],col,1.25)
            line([(shy-4,h-3),(shy-4,h+1),(shy-2,h+3),(shy+2,h+3),(shy+4,h+1),(shy+4,h-3)],col,1.3)
            if not on or header:
                for dx in (-1.6,1.6):dot(shy+dx,h-.4,.76,col)
        solo_left,lock_left=(eye+solo)/2,(solo+lock)/2
        layer_icon(0,eye,hy,True)
        dot(solo,hy,3.65,'gold' if self.solo else DIM)
        hit(solo_left,top+1,lock_left-solo_left,18,'solo_clear')
        layer_icon(3,lock,hy,True)
        tag=cols.name+tag_at_x
        if self.hide_shy:rounded(shy-7,hy-7,14,14,'name_focus',2)
        shy_icon(hy,self.hide_shy,True)
        hit(shy-7,top+1,14,18,'shy_all')
        if blur_master:rounded(blur_x-7,hy-7,14,14,'name_focus',2)
        blur_icon(hy,blur_master,'guide' if blur_master else DIM)
        hit(switches,top+1,15,18,'blur_all')
        hit(fold-6,top+1,15,18,'fold_all')
        line([(tag-5,hy+5),(tag+1,hy+5),(tag+6,hy),(tag+1,hy-5),(tag-5,hy+1),(tag-5,hy+5)],DIM,1.2)
        dot(tag-2,hy+2,.95,DIM)
        if cols.serial:centered(cols.name+serial_at+serial_size/2,hy,'#','muted',12)
        title=cols.name+lead+13
        if cols.value-title>=51:txt(title,hy-4.5,'图层名称',DIM,12,cols.value-title-3)
        elif cols.value-title>=26:txt(title,hy-4.5,'名称',DIM,12,cols.value-title-3)
        # Static heading: column sizing never changes numeric precision.
        txt(cols.start+2,hy-4.5,'属性值',DIM,12,min(cols.available,cols.matte-cols.start-4))
        if cols.matte_size:
            txt(cols.matte+6,hy-4.5,'遮罩',DIM,12,(cols.keys if cols.full else cols.parent)-cols.matte-8)
        if cols.full:
            box(cols.keys,top+4,1,12,'seam')
            centered(cols.keys+1.5*cols.spacing,hy,'关键帧',DIM,12)
        txt(px-4,hy-4.5,'父级和链接' if width>=80 else '父级',DIM,12,width-10)
        adjusting=None
        for field_name,at in cols.dividers.items():
            if action and action[0]==field_name:adjusting=at
            rounded(at-1,hy-6,2,12,'guide' if adjusting==at or hot==(field_name,) else 'tick',1)
            hit(at-6,top,12,20,field_name)
        count=max(0,int((top-bottom)/rh))
        previous_seed=self.zoom_seed
        seed=self.zoom_seed=None
        if (count and not scrub and not self.drag and not self.undone and not self.popup
                and not self.editors and not self.number_edit and not self.renaming and not self.naming):
            seed=self.zoom_seed=NavigationPreview()
        # Keep the page local to the current drag or playback run.
        # Inline editors can insert extra rows and keep their normal path.
        timeline=bool((scrub or key_move and getattr(key_move,'repaint',False)) and not self.mode and count
                      and not self.editors and not self.undone and not self.popup)
        if key_move and not self.mode and not timeline:key_move.layer_page=None
        editing=(self.key_drag or self.handle_drag or scrub) if (self.mode or timeline) and count else None
        # Graph pointer moves, marquee previews and height changes do not
        # reorganize the layer tree. Reuse the page for that input paint only.
        fit=self.framing if self.mode and count and self.smart_fit and not self.lock_height else None
        page=getattr(editing,'layer_page',None)
        check_selection=live_preview or not page
        reuse=self.reuse_page
        self.reuse_page=False
        if self.mode and count and not page and not self.popup and not self.only and not self.undone:
            if fit and fit.origin and not action and time.monotonic()<fit.began+fit.duration:
                page=fit.layer_page
            elif (reuse or self.handle_drag) and not ctx.screen.is_animation_playing:
                page=self.graph_page
        selection=self.selection_state(ctx) if page and check_selection else None
        if selection and selection!=self.native_selection:page=None
        jobs=None
        if (self.mode or timeline or seed) and count:
            layout_scope=(s.session_uid,ctx.view_layer.name,len(ctx.view_layer.objects),self.scroll,count,
                          self.search,self.hide_shy,self.only,len(self.opened),self.mode,self.full_lights)
            if timeline or scrub or seed:
                moment=None if scrub or seed else (t,s.frame_subframe)
                timescale=None if nav or seed else (self.left,span_)
                scope=layout_scope+(timescale,L,R,top,bottom,rh,unit,fps,moment,locale,
                                    self.pad,cols.parent,cols.matte_size,cols.value,cols.pitch,self.obj,self.idx)
                if scrub or seed:
                    scope+=(s.frame_start,s.frame_end,frozenset(self.marked),tuple(self.picked),
                            tuple(self.graph_pool),self.graph_solo,frozenset(self.axes))
                if live_preview or seed:
                    scope+=(tuple(self.layers),frozenset(self.opened),frozenset(self.folds.items()),
                            self.isolated,frozenset(self.solo),frozenset(self.tag_selection or ()),
                            frozenset(self.sections_closed),frozenset(self.transform_closed))
                if nav or seed:
                    scope+=(frozenset(self.pinned),frozenset(self.peek),frozenset(self.extra),
                            tuple((k,frozenset(v) if isinstance(v,set) else v) for k,v in self.filt.items()))
                if seed:seed.scope=scope
                else:layout_scope=scope
            if page and not (self.reveal or self.fx_reveal):
                if nav:page=nav.window(self,ctx,layout_scope)
                if page and page.scope==layout_scope:
                    jobs=page.resolve(ctx.view_layer.objects,self.layer_numbers)
        if jobs is None:
            page=None
            self.track_names(ctx.view_layer.objects)
        before=self.native_selection
        follow=self.sync_selection(ctx,selection) and not self.restore_scroll
        # On opening, folders stay collapsed even around the selected layer.
        if before and self.native_selection is not before:
            # Picked in the viewport: keep the layer in sight without opening its folder.
            self.peek=set(self.layers) if len(self.layers)<=8 else {self.obj}
        if before and self.reveal and self.obj:self.peek.add(self.obj)
        self.restore_scroll=False
        self.layer_rows=[]
        preview_layers=(self.box_preview if self.drag and (self.drag[0][0]=='blank' or
                        (not self.mode and self.drag[0][0]=='marquee')) else None)
        preview_rows=None
        if isinstance(preview_layers,set):
            preview_rows=self.box_rows(self.mouse[1],preview_layers)
            preview_layers={row[0] for row in preview_rows}
        self.property_bands=[]
        current_layers=set(self.layers)
        current_layers.update(key[0] for key in self.marked)
        current_layers.update(row[0] for row in self.picked)
        self.tag_hits=[]
        layer_selection=current_layers if preview_layers is None else set(preview_layers)
        # Reuse the scan across rows and graphs for this redraw only. RNA
        # references cannot be cached across undo, slot changes or deletes.
        scans={}
        def scan(obj):
            uid=obj.session_uid
            if uid not in scans:scans[uid]=animated(obj)
            return scans[uid]
        preview=None
        if not (editing and action and (action[0] in HANDLES or action[0]=='key')):handle=None
        if scrub and not page:scrub.clear()
        if timeline:
            if scrub:preview=scrub
            else:
                key_move.repaint=False
                if not page:
                    key_move.sheet=None
                    key_move.preview=SimpleNamespace(folders={})
                preview=key_move.preview
        if self.mode:
            tracks=None
            if handle:
                # Only consume a snapshot for a redraw requested by this gesture.
                # Idle redraws, undo, new selections and layout changes take the full path.
                handle_scope=(layout_scope,self.left,span_,L,R,top,bottom,rh,unit,fps,t,s.frame_subframe,
                              self.obj,self.idx,self.key,frozenset(key_move.selection if key_move else self.marked),tuple(self.picked),
                              tuple(self.graph_pool),self.graph_solo,frozenset(self.axes),locale,
                              self.pad,cols.parent,cols.matte_size,cols.value,cols.pitch)
                if getattr(handle,'repaint',False) and page and not self.undone:
                    preview=getattr(handle,'preview',None)
                    if preview:tracks=preview.resolve(handle_scope,self.graph_cache,s.objects,scan)
                handle.repaint=False
                if tracks is None:preview=handle.preview=handle.sheet=None
            if tracks is None:
                active_obj=s.objects.get(self.obj)
                tracks=self.graph_channels(s,scan(active_obj) if active_obj else [],scan)
                self.paint_curves(s,tracks)
        elif self.graph_cache.scope is not None:
            self.graph_cache=graph_view.TraceCache()
        property_selection=set(self.picked if preview_rows is None else preview_rows)
        shown_keys=self.marked if preview_rows is None else self.box_preview
        selected_channels={key[:3] for key in shown_keys}
        selected_props={key[:2] for key in shown_keys}
        rows=[]
        # Same order as the displayed rows, including those scrolled out of
        # the region. Never store Blender RNA in cross-event selection state.
        order=[]
        if page:
            numbers,listed=self.layer_numbers,self.listed
        else:
            self.property_order=order
            numbers={}
            query=self.search.casefold()
            root,ordered=folders.display_order(ctx)
            shy_filter,only,current=self.hide_shy,self.only,self.obj
            entries=[(num,obj) for num,obj in enumerate(ordered,1)
                     if not (shy_filter and obj.pm_shy) and (not query or query in obj.name.casefold())
                     and (not only or obj.name==current or obj.name in current_layers or scan(obj))]
            jobs=folders.listing(self,ctx,entries,root)
            self.fx_seen,self.fx_tokens={},set()
            listed=self.listed=set()  # Layers with a row, folded ones excluded.
        self.folder_rows=[]
        self.name_spans={}  # Where each composition's name is written.
        opened,peek,pinned_rows=self.opened,self.peek,self.pinned
        for num,obj,folder,hidden in jobs:
            if obj is None:
                if not hidden:rows.append((folder.proxy,-11,folder))
                continue
            name=obj.name
            numbers[name]=num
            if hidden and name not in peek and name not in pinned_rows:continue
            listed.add(name)
            rows.append((obj,-1,None))
            # A path is one position. Its offset never shows as three lone axes.
            if spatial.MODE in obj:self.axes.discard((obj.name,'location'))
            if name in opened:
                channels=scan(obj)
                filt=self.filt.get(obj.name)
                narrow=isinstance(filt,frozenset)
                paths={p for p,i in filt} if narrow else None
                # Full view has per-layer disclosure. Filter shortcuts (U/P/S/R/T)
                # go straight to the values without changing disclosure state.
                if not filt:rows.append((obj,-5,'变换'))
                more=False
                visible=filt or obj.name not in self.transform_closed
                properties=layer_props(obj,channels,self.full_lights) if visible else ()
                for n,path,label,axes in sorted(properties,key=panel_order):
                    if path=='location' and spatial.MODE in obj:
                        # P shows timing alongside the native translation offset.
                        if isinstance(filt,set) and path in filt:
                            for ci,fc in enumerate(channels):
                                if fc.data_path==spatial.PATH:
                                    order.append((obj.name,fc.data_path,0))
                                    rows.append((obj,ci,(None,fc)))
                        if spatial.BASE not in obj:continue
                        label='位置偏移'
                    if path=='delta_location' and spatial.BASE in obj:continue
                    if n>=4 and not filt:
                        if not more:
                            rows.append((obj,-4,'增量'))
                            more=True
                        if obj.name not in self.extra:continue
                    items=[(i,c) for i,c in enumerate(channels) if c.data_path==path and (path!='color' or c.array_index==3)]
                    if narrow and path not in paths:continue
                    if filt and not narrow and (not items if filt=='U' else path not in filt if isinstance(filt,set) else filt!=path):continue
                    if (obj.name,path) not in self.axes or not can_split(path):
                        order.append((obj.name,path,-1))
                        rows.append((obj,-2,(path,label,axes,items)))
                    else:
                        for axis,letter in enumerate(axes):
                            i,fc=next(((i,c) for i,c in items if c.array_index==axis),(-3,None))
                            if filt=='U' and fc is None:continue
                            if narrow and (path,axis) not in filt:continue
                            order.append((obj.name,path,axis))
                            rows.append((obj,i,(path,label,axis,fc,axes)))
                if obj.type!='EMPTY':self.fx_seen[obj.name]=effects.whole_state(obj)
                if narrow or not filt or filt=='U':
                    groups=additional_groups(obj,channels)
                    if obj.type=='CURVE' and not defaults.dashed(obj):
                        mod=defaults.dash_modifier(obj)
                        for sources in groups.values():
                            for entries in sources.values():
                                entries[:]=[(ci,fc) for ci,fc in entries if not (isinstance(fc,RelatedCurve) and
                                    (fc.curve.data_path==defaults.OFFSET or (mod and fc.owner==mod.node_group)))]
                    if not filt:
                        for category,fields in defaults.fields(obj):
                            expanded=(obj.name,category,False) not in self.sections_closed
                            rows.append((obj,-6,(category,'',expanded)))
                            for attr,label,unit_name in fields:
                                if attr=='DASH_SWITCH':
                                    if expanded:rows.append((obj,-10,None))
                                    continue
                                try:owner,raw=defaults.binding(obj,attr)
                                except (KeyError,ValueError,IndexError):continue
                                path=f'@{owner.session_uid}:{raw}' if owner else ''
                                matches=[(ci,fc) for ci,fc in enumerate(channels) if fc.data_path==path and (attr!='RGB' or fc.array_index<3)]
                                for sources in groups.values():
                                    for entries in sources.values():
                                        entries[:]=[pair for pair in entries if pair not in matches]
                                if not expanded:continue
                                if attr=='RGB' or not matches:
                                    rows.append((obj,-9,(attr,label,unit_name,owner,raw,matches)))
                                if attr=='RGB' and obj.type=='LIGHT':
                                    if matches:order.append((obj.name,path,-1))
                                    continue
                                for ci,fc in matches:
                                    order.append((obj.name,fc.data_path,fc.array_index))
                                    rows.append((obj,ci,(label if attr!='RGB' else None,fc)))

                    if text_ui.shown(obj) and (not filt or narrow and (('#','T') in filt or ('#','E') in filt and text_ui.T.modifier(obj))):
                        expanded=(obj.name,text_ui.CATEGORY,False) not in self.sections_closed
                        rows.append((obj,-6,(text_ui.CATEGORY,'',expanded)))
                        if expanded:
                            for row in text_ui.rows(self,obj,channels):
                                rows.append(row)
                                if row[1]>=0:order.append((obj.name,row[2][1].data_path,row[2][1].array_index))
                        groups.pop(text_ui.CATEGORY,None)

                    if (not filt or narrow and ('#','E') in filt) and effects.listing(obj):
                        expanded=(obj.name,effects.CATEGORY,False) not in self.sections_closed
                        rows.append((obj,-6,(effects.CATEGORY,'',expanded)))
                        used=set()
                        for row in effects.rows(self,obj,channels):
                            if row[1]>=0:used.add(row[1])
                            elif row[1]==-13:used.update(ci for ci,_ in row[2].matches)
                            if not expanded:continue
                            rows.append(row)
                            if row[1]>=0:order.append((obj.name,row[2][1].data_path,row[2][1].array_index))
                        # Keys of folded effects are not listed twice.
                        groups.pop(effects.CATEGORY,None)

                    for category,sources in groups.items():
                        sources={k:v for k,v in sources.items() if v}
                        if not sources:continue
                        if narrow:
                            sources={sname:[(ci,fc) for ci,fc in entries if (fc.data_path,fc.array_index) in filt]
                                     for sname,entries in sources.items()}
                            sources={sname:entries for sname,entries in sources.items() if entries}
                            if not sources:continue
                        expanded=(obj.name,category,filt=='U') not in self.sections_closed
                        rows.append((obj,-6,(category,next(iter(sources)) if len(sources)==1 else '',expanded)))
                        if not expanded:continue
                        for source,source_channels in sources.items():
                            if len(sources)>1:rows.append((obj,-7,source))
                            if obj.type=='LIGHT' and not narrow:
                                colors=[(j,f) for j,f in source_channels if isinstance(f,RelatedCurve) and f.owner==obj.data and f.curve.data_path=='color']
                                if colors:
                                    source_channels=[pair for pair in source_channels if pair not in colors]
                            else:colors=[]
                            for ci,fc in source_channels:
                                order.append((obj.name,fc.data_path,fc.array_index))
                                rows.append((obj,ci,(None,fc)))
                            if colors:
                                order.append((obj.name,colors[0][1].data_path,-1))
                                rows.append((obj,-9,('RGB','颜色','',obj.data,'color',colors)))
        # Folders only hint at keys that no row below them shows already.
        if not self.mode and not page:
            keyed_rows={ob.name for ob,i,c in rows if i>=0 or i==-2 and c[3] or i==-9 and c[5] or i in (-13,-15) and c.matches}
            folder_uids={c.uid for _,i,c in rows if i==-11}
        self.filtered_layers=numbers.keys()
        self.layer_numbers=numbers
        ink=DIM if hot==('fold_all',) else 'muted'
        fold_mark=not self.opened.isdisjoint(self.listed) or self.unfolded
        line([(fold-3,hy+2),(fold,hy-1.5),(fold+3,hy+2)] if fold_mark else
             [(fold-1.5,hy+3.5),(fold+2,hy),(fold-1.5,hy-3.5)],ink,1.5)
        inline=None
        panels=[]
        if not self.mode and count:
            for ed in self.editors.values():
                result=ed.insert(rows,self.axes,count)
                if result:
                    j,n=result
                    panels=[(p+n if p>j else p,h,v) for p,h,v in panels]
                    panels.append((j,n,ed))
            inline=next(((j,n) for j,n,ed in panels if ed is self.editor),None)
            if not inline:self.editor=None
        if getattr(self,'reveal',False):
            pos=next((k for k,(ob,i,_) in enumerate(rows) if ob.name==self.obj and i==-1),0)
            self.scroll=max(0,pos-1)
            self.reveal=False
        if follow and count:
            # Keep the list still when the newly selected layer is already visible.
            pos=next((k for k,(ob,i,_) in enumerate(rows) if i==-1 and ob.name==self.obj),None)
            if pos is not None:
                self.scroll=min(pos,max(self.scroll,pos-count+1))
        if self.fx_reveal and count:
            # Bring a new effect with its settings into view.
            at=next((k for k,(ob,i,c) in enumerate(rows) if (i==-12 and (ob.name,c[0]) or i==-15 and (ob.name,c.path))==self.fx_reveal),None)
            if at is not None:
                end=at+1
                while end<len(rows) and rows[end][1] not in (-12,-1,-11,-6) and not (rows[end][1]==-15 and rows[end][2].kind=='animator'):end+=1
                self.scroll=min(max(0,at-1),max(self.scroll,end-count))
            self.fx_reveal=None
        if inline and self.editor.reveal:
            j,n=inline
            self.scroll=max(j+n-count+1,min(self.scroll,j))
            self.editor.reveal=False
        if not page:
            self.scroll=max(0,min(self.scroll,len(rows)-count))
            self.layer_count,self.page_count=len(rows),count
            self.gutter=13 if 0<count<len(rows) else 0
        # Tree columns inside the name column, as in the Outliner. Deep levels
        # share the indentation so that names stay readable.
        name_end=cols.matte if cols.matte_size else cols.parent
        treeing=self.treeing
        trails=self.trails
        deepest=page.depth if page else max((len(trails.get(c.uid if i==-11 else ob.name,())) for ob,i,c in rows if i in (-1,-11)),default=0)
        if timeline:
            editing.layer_page=page or folders.GraphPage(layout_scope,rows,self.scroll,count,deepest)
            self.graph_page=None
        elif self.mode and count and (editing or len(rows)>count or page):
            self.graph_page=page or folders.GraphPage(layout_scope,rows,self.scroll,count,deepest)
            if editing:editing.layer_page=self.graph_page
        else:self.graph_page=None
        # A reveal or a selection change can scroll the list during layout.
        if seed and (self.scroll!=layout_scope[3] or before is not self.native_selection):
            seed=self.zoom_seed=None
        if seed:seed.remember(self.graph_page,rows,self.scroll,count,deepest)
        layout_preview=nav or seed
        if layout_preview and count and self.layer_count>count:
            if not page:
                layout_preview.index=folders.ScrollIndex(rows,None if self.mode else keyed_rows,
                                                         None if self.mode else folder_uids)
            elif seed and previous_seed and previous_seed.scope==seed.scope:
                seed.index=previous_seed.index
        space=name_end-cols.name-26-lead
        step=max(2,min(8,(space-20)/max(1,deepest)),min(14,(space-54)/max(1,deepest)))
        def tree_x(key):return cols.name+step*len(self.trails.get(key,()))
        def tree_lines(key,ry,limit=math.inf):
            for k,shade in enumerate(self.trails.get(key,())):
                gx=cols.name+step*k+2
                if gx>limit:break
                # Whole pixels, or every other level comes out thinner and pale.
                gx,thick=round(gx*unit)/unit,max(1,math.floor(unit+.5))/unit
                if shade:box(gx,ry,thick,rh,shade)
                else:
                    # Parenting is dashed, folders are solid.
                    for part in (0,.5):box(gx,ry+rh*part+1,thick,rh*.25,'muted')
        def tree_arrow(x,cy,opened,ink):
            line([(x-3,cy+2),(x,cy-1.5),(x+3,cy+2)] if opened else [(x-1.5,cy+3.5),(x+2,cy),(x-1.5,cy-3.5)],ink,1.5)
        object_ink=(*ctx.preferences.themes[0].user_interface.icon_object[:3],1.)
        def type_icon(obj,x,cy,dim):
            ink='muted' if dim else object_ink
            kind=obj.type
            if kind=='MESH':line([(x-4.5,cy+3.5),(x+4.5,cy+3.5),(x,cy-4.5),(x-4.5,cy+3.5)],ink,1.3)
            elif kind=='EMPTY':
                line([(x,cy+5),(x,cy-1),(x-5,cy-4)],ink,1.3)
                line([(x,cy-1),(x+5,cy-4)],ink,1.3)
            elif kind=='CAMERA':
                line([(x-5,cy+3),(x+1,cy+3),(x+1,cy-3),(x-5,cy-3),(x-5,cy+3)],ink,1.3)
                line([(x+1,cy),(x+5,cy+3),(x+5,cy-3),(x+1,cy)],ink,1.3)
            elif kind=='LIGHT':
                ring(x,cy+1.2,3.3,ink)
                line([(x-1.7,cy-4.3),(x+1.7,cy-4.3)],ink,1.3)
            elif kind in ('CURVE','CURVES','SURFACE'):line([(x-5,cy-3),(x-2.5,cy+3),(x+2,cy-3),(x+4.5,cy+3)],ink,1.3)
            elif kind=='FONT':txt(x-3,cy-4.5,'a',ink,13,literal=True)
            else:ring(x,cy,3.8,ink)
        def draw_folder(folder,ry,y):
            cy=y+13
            names,ids,locked,shy_on=folder.stats if page else folders.folder_stats(folder)
            picked=sum(n in layer_selection for n in names)
            whole=0<picked==len(names) or folder.uid in self.folder_picks
            target=self.drop_folder==folder.uid and action and action[0]=='stack'
            self.folder_rows.append((ry,ry+rh,folder.uid))
            tag_color=folders.tint(ctx,folder.col) or rgb('muted')
            box(0,ry,L,rh-1,'layer_selected' if whole else 'rail')
            if not whole:stamp(L/2,ry+(rh-1)/2,L,rh-1,0,fade(tag_color,.1))
            if not whole and 0<mouse_x<L and ry<=mouse_y<ry+rh and not self.popup:box(0,ry,L,rh-1,'row')
            hit(0,ry,L,rh,'folder',folder.uid)
            if picked and not whole:box(0,ry,2,rh-1,'guide')
            isolated=bool(ids) and ids<=self.solo
            side=min(rh-2,solo-eye-2)
            for cx,on in ((solo,isolated),(lock,locked)):
                stamp(cx,cy,side,side,1.8,'field_text' if on else fade('layer_text',.035),1/unit,fade('layer_text',.45))
            off=folder.layer.exclude
            if not folder.layer.hide_viewport and not off:
                layer_icon(0,eye,cy,dim=folder.col.hide_viewport or bool(self.solo) and not ids&self.solo)
            hit(eye-(solo-eye)/2,ry,solo-eye,rh,'folder_eye',folder.uid)
            if isolated:dot(solo,cy,3.4,'field')
            hit(solo_left,ry,lock_left-solo_left,rh,'folder_solo',folder.uid)
            if locked:layer_icon(3,lock,cy,size=side,ink='field')
            hit(lock_left,ry,(lock+shy)/2-lock_left,rh,'folder_lock',folder.uid)
            shy_icon(cy,shy_on)
            hit((lock+shy)/2,ry,switches-(lock+shy)/2,rh,'folder_shy',folder.uid)
            left=tree_x(folder.uid)
            tree_lines(folder.uid,ry)
            tree_arrow(left+2,cy,folder.open,FG)
            hit(left-6,ry,15,rh,'folder_fold',folder.uid)
            box(left+9,cy+2,12,3,tag_color)
            box(left+10,cy-5,10,6,tag_color)
            box(left+13,cy-1.5,4,1.5,'rail')
            start=left+26
            label='显示全部  ×' if self.isolated==folder.uid else '已停用' if off else '%d 层'%len(names)
            if folder.col.hide_render and not off and self.isolated!=folder.uid:label=translate(label)+' · '+translate('不渲染')
            blf.size(font,round(11*unit))
            room=blf.dimensions(font,translate(label))[0]/unit+8
            self.name_at[folder.uid]=start,ry,cols.parent-start-5,rh
            # A group has no matte or parent, so its name may use their columns.
            txt(start,y+8,folder.name,'name_ink' if whole else 'muted' if off else FG,13,L-start-room-8,literal=True)
            blf.size(font,round(11*unit))
            at=min(start+blf.dimensions(font,folder.name)[0]/unit+10,L-room)
            txt(at,y+8,label,'gold' if self.isolated==folder.uid else 'name_ink' if whole else 'muted',12)
            if self.isolated==folder.uid:hit(at-4,ry,room+4,rh,'folder_focus',folder.uid)
            if target:line([(1,ry),(L-1,ry),(L-1,ry+rh),(1,ry+rh),(1,ry)],'gold',1.3)
            if self.mode:return
            box(L,ry,R-L,rh,'lineband')
            if not names:return
            if page:
                a,b,times=preview.folders[folder.uid]
            else:
                a,b,times=folders.summary(self,s,folder,keyed_rows,folder_uids)
                if timeline:preview.folders[folder.uid]=(a,b,times)
                elif seed:seed.folders[folder.uid]=(a,b,times)
            pulled=action and action[0] in ('move','left','right') and self.offset and set(names)&set(self.move_names)
            follows=len(pulled)==len(names) if pulled else False
            if pulled and self.reach:
                follows=set(names)<=self.reach[0].keys()
                pulled=pulled&self.reach[0].keys()
            if pulled:
                spans=[(span(o,s),o.name) for o in folder.members()]
                heads=[u+(self.strip_shift(s,'left',n) if n in pulled and action[0]!='right' else 0) for (u,_),n in spans]
                tails=[v+(self.strip_shift(s,'right',n) if n in pulled and action[0]!='left' else 0) for (_,v),n in spans]
                a,b=min(heads),max(tails)
            if action and action[0]=='move' and follows:times=[t+self.offset for t in times]
            x,z=max(L,X(a)),min(R,X(b+1))
            lo=(round(ry*unit)+1)/unit
            hi=(round((ry+rh)*unit)-1)/unit
            if z>x:
                # Same strip as a layer: height, corners and clipped ends.
                clipped=(1 if X(a)<L else 0)+(2 if X(b+1)>R else 0)
                fill=label_strip(tag_color,whole)
                # Quiet until selected: many folders in a row must not outshine the layers.
                if not whole:fill=fade(fill,.3 if self.solo and not ids&self.solo else .62)
                stamp((x+z)/2,(lo+hi)/2,max(1/unit,z-x),hi-lo,corner,fill,kind=(0,clipped))
                hit(x,lo,z-x,hi-lo,'folder_strip',folder.uid)
                grip=min(7,(z-x)*.28)
                if X(a)>=L:hit(x-3,ry,3+grip,rh,'folder_left',folder.uid)
                if X(b+1)<=R:hit(z-grip,ry,3+grip,rh,'folder_right',folder.uid)
                if pulled and z-x>8 and action[0]!='move':
                    left=action[0]=='left'
                    guides(X(a) if left else X(b+1))
                    edge=x+2 if left else z-2
                    rounded(edge-2,lo,4,hi-lo,'guide',1.5)
                    dot(edge,(lo+hi)/2,1.,'edge')
            last=-99
            for t in times[bisect_left(times,self.left):bisect_right(times,self.left+span_)]:
                kx=X(t)
                if kx-last>=5 and L+3<kx<R-3:
                    stamp(kx,(lo+hi)/2,6,6,0,'timeline_key',kind=glyphs['normal'])
                    last=kx
            col=bpy.data.collections.get(folder.name) if page else folder.col
            if folder.uid and col and col.pm_tags and z>x:
                draw_tags(col.pm_tags,folder.uid,folders.NAME+str(folder.uid),x,z,lo,hi,(lo+hi)/2,
                          self.offset if pulled and action[0]=='move' and len(pulled)==len(names) else 0,(a,b))
        def draw_tags(tags,uid,name,x,z,lo,hi,mid,dt,within):
            """Labels on a strip, right to left so that each one ends where the next begins."""
            end=z
            for marker in sorted(tags,key=lambda t:t.frame,reverse=True):
                t=marker.frame+dt
                px_tag=X(t)
                if not (within[0]<=t<=within[1] and x<=px_tag<z):continue
                label=marker.name[:80]
                blf.size(font,round(11*unit))
                tw=min(end-px_tag-1,blf.dimensions(font,label)[0]/unit+13)
                token=(uid,marker.frame,marker.as_pointer())
                chosen=self.tag_selection and token in self.tag_selection
                if tw>12:
                    rounded(px_tag+1,lo+2,tw-1,hi-lo-4,'name_focus' if chosen else 'floating',2)
                    txt(px_tag+8,mid-4,label,'name_ink' if chosen else 'tip_text',12,tw-11,literal=True)
                right=min(end,px_tag+max(5,tw))
                box(px_tag,lo,min(4,right-px_tag),hi-lo,(*marker.color,1.))
                if chosen:box(px_tag,lo,right-px_tag,2,'guide')
                self.tag_hits.append((px_tag,lo,right,hi,name,marker.frame))
                end=px_tag
        ui=SimpleNamespace(cols=cols,L=L,rh=rh,unit=unit,font=font,FG=FG,DIM=DIM,hot=hot,action=action,frame=s.frame_current_final,
            box=box,line=line,dot=dot,txt=txt,stamp=stamp,rounded=rounded,centered=centered,hit=hit,stopwatch=stopwatch,translate=translate,
            number_edit=draw_number_edit,tree=lambda name,ry:tree_lines(name,ry,line_end))
        start_row=page.skip if page else self.scroll
        visible=rows[start_row:start_row+count]
        if live_preview:live_preview.pointer(self,mouse_x,mouse_y,hot,top,rh)
        backdrop=(scrub or handle) if (preview or scrub) and (live_preview or mouse_x>L) and not self.popup and not self.number_edit else None
        if nav and (timeline or nav.scrolling):backdrop=None
        now=t+s.frame_subframe
        targets=(self.hit,self.dots,self.property_bands,self.tag_hits) if timeline else (self.hit,)
        with handle_rows(self,backdrop,visible,top,rh,unit,now,targets) as sheet:
            for row,(obj,i,c) in enumerate(visible):
                ry=top-rh*(row+1)
                y=ry+rh/2-13
                if sheet and sheet.reuse(row,obj,i,c,self,ry,rh,targets):continue
                if i==-8:continue
                if i==-11:
                    draw_folder(c,ry,y)
                    continue
                self.layer_rows.append((ry,ry+rh,obj.name))
                active=obj.name==self.obj and preview_layers is None
                def arrow(cx,opened):
                    cy=y+13
                    line([(cx-4,cy+2),(cx,cy-2),(cx+4,cy+2)] if opened else
                         [(cx-2,cy+4),(cx+2,cy),(cx-2,cy-4)],FG if (i!=-1 or active or in_selection) and hover(cx,cy) else DIM,1.35)
                if not self.mode and i==-1:
                    box(L,ry,R-L,rh,'lineband')
                if i!=-1 and 0<mouse_x<L and ry<=mouse_y<ry+rh and not self.popup:
                    box(0,ry,L,rh,'row')
                display=[]
                if i!=-1:
                    cols.nest(tree_x(obj.name)+lead+(26 if treeing else 24))
                    line_end=cols.heading-18
                    if i not in (-6,-5,-4):tree_lines(obj.name,ry,line_end)
                if i<-11:
                    ui.arrow,ui.timeline_key=arrow,timeline_key
                    if i==-12:effects.draw_header(self,ui,obj,c,ry,y)
                    elif i==-14:effects.draw_more(self,ui,obj,c,ry,y)
                    elif i==-15:display=text_ui.draw(self,ui,obj,c,ry,y)
                    else:display=effects.draw_row(self,ui,obj,c,ry,y)
                    if not display:continue
                    token=(obj.name,display[0][1].data_path,display[0][1].array_index)
                if i==-10:
                    start=min(cols.label-13,max(24,cols.start-78))
                    txt(start,y+8,'虚线',DIM,13,cols.start-start-2)
                    cx,cy=cols.start+9,y+13
                    enabled=defaults.dashed(obj)
                    stamp(cx,cy,13,13,2.5,'number_ink' if enabled else 'well',1,'number_ink' if enabled else 'muted')
                    if enabled:line([(cx-4,cy),(cx-1,cy-3),(cx+4,cy+3)],'ruler',1.8)
                    hit(start-3,ry,cols.start-start+26,rh,'dash',obj.name)
                    continue
                if i==-9:
                    attr,label,suffix,owner,raw,matches=c
                    cy=y+13
                    start=min(cols.label-13,max(24,cols.start-78))
                    cx=cols.keys+1.5*cols.spacing
                    here=any(abs(k.co.x-s.frame_current_final)<.0001 for _,fc in matches for k in fc.keyframe_points)
                    key='RGB' if attr=='RGB' else defaults.token(obj,attr)
                    if attr=='RGB' and obj.type=='LIGHT' and matches:
                        display=matches
                        token=(obj.name,matches[0][1].data_path,-1)
                        lit=token in property_selection or token[:2] in selected_props
                        property_highlight(start,cols.value,lit)
                        hit(start-3,ry,cols.start-start+3,rh,'group',*token[:2])
                    txt(start,y+8,label,DIM,13,cols.start-start-2)
                    if attr=='RGB' and not owner and obj.active_material:
                        txt(cols.start,y+8,'材质节点',DIM,12,cols.available)
                        continue
                    stopwatch(start-13,cy,here)
                    hit(start-23,ry,20,rh,'default_key',obj.name,key)
                    if here:timeline_key(cx,cy,'timeline_selected')
                    else:line([(cx-4.7,cy),(cx,cy+4.7),(cx+4.7,cy),(cx,cy-4.7),(cx-4.7,cy)],DIM,1.3)
                    hit(cx-cols.spacing/2,ry,cols.spacing,rh,'default_key',obj.name,key)
                    if attr=='RGB':
                        color=owner.path_resolve(raw)[:3] if owner else (.8,)*3
                        swatch=tuple(min(1,max(0,v))**(1/2.2) for v in color)+(1.,)
                        rounded(cols.start,cy-6,min(42,cols.available),12,swatch,2)
                        hit(cols.start,ry,min(42,cols.available),rh,'tint',obj.name)
                    else:
                        value_id=('channel_value',obj.name,key,0)
                        if self.number_edit and self.number_edit.token==value_id:
                            draw_number_edit(self.number_edit,cols.start,y,cols.available)
                        else:txt(cols.start+2,y+8,(path_number if obj.type=='CURVE' else display_number)(defaults.scalar_value(owner,raw))+suffix,'number_ink',13,cols.available-2)
                        hit(cols.start,ry,min(90,cols.available),rh,*value_id)
                    if not display:continue
                if i==-6:
                    title,source,expanded=c
                    box(0,ry,L,rh-1,'rail')
                    box(0,ry,L,1/unit,'well')
                    tree_lines(obj.name,ry,line_end)
                    arrow(cols.heading-12,expanded)
                    txt(cols.heading,y+8,title,'layer_text',13,cols.start-cols.heading)
                    if source:txt(cols.start+2,y+8,source,'muted',12,L-cols.start-6,literal=True)
                    hit(cols.heading-22,ry,L-cols.heading+22,rh,'section',obj.name,title,self.filt.get(obj.name)=='U')
                    if title==text_ui.CATEGORY:text_ui.draw_section(self,ui,obj,ry,y)
                    continue
                if i==-7:
                    txt(cols.delta_heading,y+8,c,'muted',12,L-cols.delta_heading-6)
                    continue
                if i in (-5,-4):
                    main=i==-5
                    indent=cols.heading if main else cols.delta_heading
                    expanded=obj.name not in self.transform_closed if main else obj.name in self.extra
                    edge=0 if main else indent-22
                    box(edge,ry,L-edge,rh-1,'rail' if main else 'row')
                    box(edge,ry,L-edge,1/unit,'well')
                    tree_lines(obj.name,ry,line_end)
                    arrow(indent-12,expanded)
                    txt(indent,y+8,c,'layer_text' if main else DIM,13)
                    hit(indent-22,ry,L-indent+22,rh,'transform' if main else 'extra',obj.name)
                    continue
                if i==-1:
                    in_selection=obj.name in layer_selection
                    has_matte=cols.matte_size and obj.type=='MESH'
                    tree_left=tree_x(obj.name)
                    icon_x=tree_left+lead
                    text_x=icon_x+(26 if treeing else 29 if comps.is_layer(obj) else 13)
                    moving=action and action[0] in ('move','left','right') and obj.name in self.move_names and self.offset!=0 and (not self.reach or obj.name in self.reach[0])
                    row_color='hotrow' if moving else 'layer_selected' if active or in_selection else 'layer_row'
                    box(0,ry,L,rh-1,row_color)
                    if active or in_selection:
                        blf.size(font,round(11*unit))
                        end=min(name_end-1,max(cols.value,text_x+blf.dimensions(font,obj.name)[0]/unit+5))
                        focus_x=tree_left-4
                        box(focus_x,ry,end-focus_x,rh-1,'name_focus')
                    hit(0,ry,L,rh,'select',obj.name,-1)
                    isolated=obj.session_uid in self.solo
                    subdued=bool(self.solo) and not isolated
                    side=min(rh-2,solo-eye-2)
                    for cx,on in ((solo,isolated),(lock,obj.pm_lock)):
                        stamp(cx,y+13,side,side,1.8,'field_text' if on else fade('layer_text',.035),
                              1/unit,fade('layer_text',.45))
                    if not obj.hide_get():
                        layer_icon(0,eye,y+13,dim=subdued or obj.hide_viewport or obj.name in self.veiled,ink='eye_'+row_color)
                    hit(eye-(solo-eye)/2,ry,solo-eye,rh,'eye',obj.name)
                    if isolated:dot(solo,y+13,3.4,'field')
                    hit(solo_left,ry,lock_left-solo_left,rh,'solo',obj.name)
                    if obj.pm_lock:layer_icon(3,lock,y+13,size=side,ink='field')
                    hit(lock_left,ry,(lock+shy)/2-lock_left,rh,'lock',obj.name)
                    shy_icon(y+13,obj.pm_shy)
                    hit((lock+shy)/2,ry,switches-(lock+shy)/2,rh,'shy',obj.name)
                    if workflow.blur_layer(obj):
                        enabled=obj.cycles.use_motion_blur
                        if s.render.engine=='CYCLES':
                            blur_icon(y+13,enabled,'guide' if enabled and blur_master else DIM)
                            hit(switches,ry,15,rh,'blur',obj.name)
                        else:
                            line([(blur_x-3,y+13),(blur_x+3,y+13)],'muted',1)
                            hit(switches,ry,15,rh,'blur_unavailable')
                    tag=tree_left+tag_at_x
                    shade=folders.tint(ctx,obj.instance_collection) if obj.pm_label==20 and comps.is_layer(obj) else None
                    box(tag-6,y+7,12,12,shade or layer_color(obj))
                    ink='name_ink' if active or in_selection else 'muted' if subdued else 'layer_text'
                    if cols.serial:txt(tree_left+serial_at,y+8,str(numbers[obj.name]),ink if active or in_selection else DIM,12)
                    tree_lines(obj.name,ry)
                    if comps.is_layer(obj):
                        blf.size(font,round(13*unit))
                        self.name_spans[obj.name]=(text_x-3,min(name_end,text_x+blf.dimensions(font,obj.name)[0]/unit+3))
                        # A stacked frame distinguishes a composition from a plain Empty.
                        ix=icon_x+(8 if treeing else 12)
                        line([(ix,y+10),(ix,y+18),(ix+10,y+18),(ix+10,y+10),(ix,y+10)],ink,1.1)
                        line([(ix+3,y+7),(ix+13,y+7),(ix+13,y+15)],ink,1.1)
                    elif treeing:type_icon(obj,icon_x+15,y+13,subdued or obj.hide_get())
                    self.name_at[obj.session_uid]=text_x,ry,name_end-text_x-5,rh
                    # Like a folder's count: how many layers hang below, and a switch for them.
                    nest=self.nests.get(obj.name)
                    room=0
                    if nest:
                        label='%d 层'%nest[2]
                        blf.size(font,round(11*unit))
                        room=blf.dimensions(font,translate(label))[0]/unit+22
                        if name_end-text_x<room+40:label,room='',16
                    txt(text_x,y+8,obj.name,ink,13,name_end-text_x-room-5,literal=True)
                    hit(cols.name-4,ry,name_end-cols.name+4,rh,'select',obj.name,-1)
                    tree_arrow(tree_left+2,y+13,obj.name in self.opened,ink)
                    hit(tree_left-6,ry,15,rh,'expand',obj.name)
                    hit(tag-8,ry,16,rh,'label',obj.name)
                    if room:
                        uid,unfolded,_=nest
                        blf.size(font,round(11*unit))
                        at=min(text_x+blf.dimensions(font,obj.name)[0]/unit+10,name_end-room)
                        shade=ink if active or in_selection else 'muted'
                        if label:txt(at,y+8,label,shade,12)
                        tree_arrow(at+room-10,y+13,unfolded,shade)
                        hit(at-4,ry,room+2,rh,'folder_fold',uid)
                    cy=y+13
                    if has_matte:
                        mx=cols.matte
                        mod=matte.modifier(obj)
                        src=matte.source(mod)
                        tint='gold' if action==('matte_link',obj.name) else 'value_ink' if src and mod.show_viewport else DIM
                        whip(mx+10,cy,tint)
                        hit(mx,ry,20,rh,'matte_link',obj.name)
                        badge=33 if mod and cols.matte_size>=106 else 0
                        fw=cols.matte_size-23-badge
                        rounded(mx+20,cy-8,fw,16,'field',2)
                        caption=src.name if src else '源缺失' if mod else '无遮罩' if fw>=61 else '无'
                        txt(mx+24,cy-5,caption,'field_text' if not mod or src else 'gold',12,fw-20,literal=bool(src))
                        ax=mx+20+fw-9
                        smooth_line([(ax-3,cy+2),(ax,cy-1),(ax+3,cy+2)],'field_text',1.05)
                        hit(mx+20,ry,fw,rh,'matte_field',obj.name)
                        if badge:
                            centered(cols.parent-19,cy,matte.MODES[mod.operation] if mod.show_viewport else '停用',tint,12)
                            hit(cols.parent-35,ry,34,rh,'matte_mode',obj.name)
                    elif cols.matte_size:
                        centered(cols.matte+cols.matte_size/2,cy,'—','muted',12)
                    col='gold' if self.drag and self.drag[0]==('link',obj.name) else DIM
                    if (active or in_selection) and hover(px,cy):col='gold'
                    # Pick whip: a round central pin and one open, tapered turn.
                    whip(px,cy,col)
                    hit(px-10,ry,20,rh,'link',obj.name)
                    hovered=(active or in_selection) and hover(px+width/2-3,cy,width-26)
                    parent_ink=FG if hovered else 'field_text'
                    rounded(px+10,y+5,width-26,16,'hover' if hovered else 'field',2)
                    if width>=70:
                        txt(px+15,y+8,obj.parent.name if obj.parent else ('无父级' if width>=90 else '无'),parent_ink,12,width-44,literal=bool(obj.parent))
                    arrow_x=L-13 if width>=70 else px+width/2-3
                    smooth_line([(arrow_x-3,y+15),(arrow_x,y+12),(arrow_x+3,y+15)],parent_ink,1.05)
                    hit(px+10,ry,width-25,rh,'parent_field',obj.name)
                elif i==-2:
                    path,label,axes,display=c
                    property_row(obj,path,label,axes,display,y)
                elif i not in (-13,-15) and len(c)==5:
                    path,label,a,fc,axes=c
                    if fc:display=[(i,fc)]
                    property_row(obj,path,label,axes,display,y,a)
                elif i not in (-9,-13,-15):  # The RGB swatch already supplied its grouped channels.
                    _,fc=c
                    label,detail=describe_channel(obj,fc)
                    if c[0]:label,detail=c[0],''
                    token=(obj.name,fc.data_path,fc.array_index)
                    if token in self.fx_tokens:detail=''
                    lit=token in property_selection or (active and self.idx==i and self.prop==fc.data_path)
                    lit=lit or token in selected_channels
                    cx=cols.keys+1.5*cols.spacing
                    cy=y+13
                    keys=fc.keyframe_points
                    lo,hi=0,len(keys)
                    while lo<hi:
                        mid=(lo+hi)//2
                        if keys[mid].co.x<now-.0001:lo=mid+1
                        else:hi=mid
                    here=lo<len(keys) and abs(keys[lo].co.x-now)<.0001
                    start=min(cols.label-13,max(24,cols.start-78))
                    property_highlight(start,cols.value,lit)
                    stopwatch(start-13,cy,here)
                    hit(start-23,ry,20,rh,'channel_key',*token)
                    if self.mode and token[:2] in self.curve_inks:box(start-4,ry+5,2,rh-11,self.curve_inks[token[:2]])
                    txt(start,y+8,label,FG if lit else DIM,13,cols.start-start-2)
                    source=fc.owner if isinstance(fc,RelatedCurve) else obj
                    raw_path=fc.curve.data_path if isinstance(fc,RelatedCurve) else fc.data_path
                    property_whip(token,cy,source,raw_path,start-28)
                    actual=fx.read(source,raw_path,fc.array_index) if fx.state(source,raw_path,fc.array_index) else fc.evaluate(now)
                    value=display_number(actual*100)+'%' if fc.data_path=='color' else display_number(actual)
                    if fc.data_path==spatial.PATH:value=display_number(actual*factor(spatial.PATH,0,obj))+'%'
                    elif effects.owns(fc.data_path):
                        ratio=factor(fc.data_path,fc.array_index,obj)
                        value=path_number(round(actual*ratio,4))+('°' if ratio!=1 else effects.unit(obj,fc.data_path))
                    elif obj.type=='CURVE' and c[0]:value=path_number(actual)
                    value_id=('channel_value',*token)
                    blf.size(font,round(11*unit))
                    cell=min(cols.available,max(41,blf.dimensions(font,value)[0]/unit+8))
                    hit(start-3,ry,cols.start-start+3,rh,'channel',*token)
                    if self.number_edit and self.number_edit.token==value_id:
                        draw_number_edit(self.number_edit,cols.start,y,cols.available)
                        cell=max(cell,self.number_edit.rect[2])
                    else:
                        if action==value_id:stamp(cols.start+cell/2,cy,cell,17,3,'focus',1.,'guide')
                        elif hot==value_id:stamp(cols.start+cell/2,cy,cell,17,3,'hover',.85,'muted')
                        driver=fx.state(source,raw_path,fc.array_index)
                        active_expr=not driver.mute if driver else self.editor and self.editor.token==token
                        txt(cols.start+2,y+8,value,FG if hot==value_id else 'driven' if active_expr else 'number_ink',13,cols.available-2)
                    hit(cols.start,ry,cell,rh,*value_id)
                    detail_x=cols.start+cell+6
                    if detail and cols.keys-detail_x>20:txt(detail_x,y+8,detail,'muted',12,cols.keys-detail_x-4)
                    if cols.keys>detail_x:hit(detail_x,ry,cols.keys-detail_x,rh,'channel_detail',*token)
                    for direction,enabled in ((-1,lo>0),(1,keys[-1].co.x>now+.0001)):
                        x=cx+direction*cols.spacing
                        line([(x-2*direction,cy-4),(x+2*direction,cy),(x-2*direction,cy+4)],DIM if enabled else 'tick',1.3)
                        hit(x-cols.spacing/2,ry,cols.spacing,rh,'channel_seek',*token,direction)
                    if here:timeline_key(cx,cy,'timeline_selected')
                    else:line([(cx-4.7,cy),(cx,cy+4.7),(cx+4.7,cy),(cx,cy-4.7),(cx-4.7,cy)],DIM,1.3)
                    hit(cx-cols.spacing/2,ry,cols.spacing,rh,'channel_key',*token)
                    display=[(i,fc)]
                if self.mode:continue

                if c is None:
                    a,b=span(obj,s)
                    source_in,source_out=motion.source_span(obj,s,a,b)
                    x,z=max(L,X(a)),min(R,X(b+1))
                    intent=action[0] if moving else ''
                    # Share the row's pixel grid with the hit area and trim handles.
                    lo=(round(ry*unit)+1)/unit
                    hi=(round((ry+rh)*unit)-1)/unit
                    mid=(lo+hi)/2
                    if moving:
                        if intent=='move':
                            source_in+=self.offset
                            source_out+=self.offset
                        if intent=='move' and self.offset and z>x:
                            stamp((x+z)/2,mid,z-x,hi-lo,0,fade('guide',.1),1.,fade('guide',.55))
                        a+=self.strip_shift(s,intent,obj.name) if intent!='right' else 0
                        b+=self.strip_shift(s,intent,obj.name) if intent!='left' else 0
                        x,z=max(L,X(a)),min(R,X(b+1))
                        if intent=='left':guides(X(a))
                        elif intent=='right':guides(X(b+1))
                    lit=bool(active or in_selection or moving)
                    if obj.pm_label:fill=label_strip(layer_color(obj),lit)
                    else:fill='strip_active' if lit else 'strip'
                    if subdued and not moving:fill=fade(fill,.45)
                    # Visual only. Keep grips and selection on the visible strip.
                    if source_in<a or source_out>b:
                        ghost=fade(fill,.28*rgb(fill)[3])
                        for u,v in motion.trim_regions(source_in,source_out,a,b,L,R,X):
                            stamp((u+v)/2,mid,v-u,hi-lo,0,ghost)
                    if z>x:
                        # Clip square at a viewport boundary, round only real layer ends.
                        clipped=(1 if X(a)<L else 0)+(2 if X(b+1)>R else 0)
                        stamp((x+z)/2,mid,max(1/unit,z-x),hi-lo,corner,fill,kind=(0,clipped))
                        if z-x>8 and intent in ('left','right'):
                            edge=x+2 if intent=='left' else z-2
                            rounded(edge-2,lo,4,hi-lo,'guide',1.5)
                            dot(edge,mid,1.,'edge')
                        hit(x,lo,z-x,hi-lo,'move',obj.name)
                        grip=min(7,(z-x)*.28)
                        if X(a)>=L:hit(x-3,ry,3+grip,rh,'left',obj.name)
                        if X(b+1)<=R:hit(z-grip,ry,3+grip,rh,'right',obj.name)
                        # Keep labels separate from the underlying strip grips.
                        draw_tags(obj.pm_tags,obj.session_uid,obj.name,x,z,lo,hi,mid,self.offset if intent=='move' else 0,(a,b))
                else:
                    row_token=(obj.name,path,-1 if i==-2 else a) if i==-2 or i not in (-13,-15) and len(c)==5 else token
                    self.property_bands.append((ry,ry+rh,row_token))
                    if sheet and row in sheet.split:
                        # Each timeline dot contributes one hit at the end of its row.
                        row_hits,row_dots=sheet.records[row][:2]
                        if row_dots:
                            hits.extend(row_hits[-len(row_dots):])
                            self.dots.extend(row_dots)
                        continue
                    dots={}
                    resting=set()
                    offset=self.offset if (action and action[0]=='move' and obj.name in (self.reach[0] if self.reach else self.move_names)
                                           and display and (not isinstance(display[0][1],RelatedCurve) or self.reach and
                                           display[0][1].owner.session_uid in self.reach[1])) else 0
                    first=self.left-offset
                    for ci,fc in sorted(display,key=lambda item:item[0]!=self.idx):
                        keys=fc.keyframe_points
                        for k in visible_keys(keys,first,first+span_):
                            p=keys[k]
                            tt=p.co.x
                            if tt not in dots:
                                dots[tt]=[set(),('key',obj.name,ci,k,i in (-2,-9,-13)),symbol(keys,k)]
                                if len(display)>1 and still(keys,k):resting.add(tt)
                            elif tt in resting and not still(keys,k):
                                dots[tt][2]=symbol(keys,k)
                                resting.discard(tt)
                            dots[tt][0].add((obj.name,fc.data_path,fc.array_index,tt))
                    for tt,(ids,meta,kind) in dots.items():
                        x=X(tt+offset)
                        if L+5<x<R-5:
                            cy=y+13
                            chosen=self.chosen(ids,x,cy)
                            ink='timeline_selected' if chosen else 'timeline_hover' if hot==meta else 'timeline_key'
                            timeline_key(x,cy,ink,kind)
                            hit(x-7,cy-8,14,16,*meta)
                            self.dots.append((x,cy,ids,meta))
        o=s.objects.get(self.obj)
        cs=scan(o) if o else []
        if self.prop and self.axis>=0:
            self.idx=next((ci for ci,fc in enumerate(cs) if fc.data_path==self.prop and fc.array_index==self.axis),-1)
        self.idx=min(self.idx,max(0,len(cs)-1))
        ks=cs[self.idx].keyframe_points if cs and self.idx>=0 else []
        self.key=max(0,min(self.key,len(ks)-2))
        if self.mode and H>160:
            # An operator resolves every attribute through RNA. With many curves
            # those lookups cost more than the drawing, so read them once.
            g_left,g_length,g_marked,g_mode,g_axes,g_drag=self.left,span_,self.marked,self.mode,self.axes,self.drag
            g_dots,g_inks=self.dots,self.curve_inks
            pitch=(R-L)/g_length
            boxing=bool(g_drag and g_drag[0][0]=='marquee')
            def X(t):return L+(t-g_left)*pitch
            self.graph_range=None
            track_ids={(name,ci):(fc.data_path,fc.array_index) for name,ci,fc in tracks}
            self.junctions={}
            active=(self.obj,self.idx)
            spotlight=active if g_marked or self.picked else None
            target=g_drag[0] if g_drag else hot
            if target:
                if target[0] in HANDLES:spotlight=target[2:4]
                elif target[0] in ('curve','key'):spotlight=target[1:3]
                elif target[0] in ('group','property_space','value','channel_value','channel'):
                    spotlight=next((row for row,(p,a) in track_ids.items() if row[0]==target[1]
                                    and p==target[2] and (len(target)<4 or target[3] in (-1,a))),spotlight)
            if spotlight not in track_ids:spotlight=None
            self.grip_ids={}
            speed_rows=self.speed_rows={}
            crowded=preview.crowded if preview else len(tracks)>3 or bool(self.graph_pool and g_inks)
            cache=self.graph_cache
            cache.begin((g_mode,g_left,g_length,L,R,unit,fps,top,crowded),g_marked,hot,active,self.key,
                        navigating=nav is not None)
            gains=self.gains
            offset=0
            bundles={}
            singles=[]
            for name,ci,fc in tracks:
                if g_mode==2 and vector_property(s.objects[name],fc.data_path,g_axes):
                    bundles.setdefault((name,fc.data_path),[]).append((name,ci,fc))
                else:singles.append((name,ci,fc))
            for (name,path),group in sorted(bundles.items()):
                if len(group)==1:
                    singles.extend(group)
                    continue
                gain=gains.get((name,path),1.)
                shade=g_inks.get((name,path),'combined_curve')
                current=any((n,i)==active for n,i,c in group)
                ci=self.idx if current else group[0][1]
                if preview and not key_move:offset=preview.offsets[name,ci]
                trace=cache.track(name,path,ci,group,shade,gain,offset)
                if trace is None:
                    offset+=len(cache.traces[-1].group_segments)
                    continue
                by_index={i:c for n,i,c in group}
                primary=by_index[ci].keyframe_points
                focus=primary[min(self.key,len(primary)-1)].co.x
                for ts,vs,ids,live in speed_intervals(group,g_left,g_left+g_length,
                                                       fps,(R-L)*unit/g_length,(top-84)*unit):
                    start,end=ts[0],ts[-1]
                    offset+=1
                    slot=-offset
                    trace.group_segments[name,ci,slot]=(set(ids.get(start,())),set(ids.get(end,())))
                    selected=all(keys & g_marked for keys in trace.group_segments[name,ci,slot])
                    default=current and not g_marked and start<=focus<end
                    shown=vs if gain==1 else [v*gain for v in vs]
                    if start<g_left or end>g_left+g_length:
                        trace.samples.extend(visible_values(ts,shown,X,L,R))
                    else:trace.samples.extend(shown)
                    if end>start:
                        trace.lines.append((name,ci,slot,shade,ts,shown,selected or default))
                    for out,frame,v in ((True,start,vs[0]),(False,end,vs[-1])):
                        if frame not in ids or not L+5<X(frame)<R-5:continue
                        members=ids[frame]
                        ident=min(members,key=lambda k:(members[k][2]!=ci,k[2]))
                        trace.grouped_ids[ident]=set(members)
                        meta=members[ident]
                        if meta not in trace.connections and (not crowded or hot==meta or not g_marked.isdisjoint(members)):
                            joints_=[(by_index[i],k) for _,_,i,k,_ in members.values()
                                     if joinable(by_index[i].keyframe_points,k)]
                            if joints_:trace.connections[meta]=bound(joints_)
                        rates=trace.group_rates.setdefault((name,path,frame),{})
                        if rates and abs(next(iter(rates.values()))-v)<=max(1e-5*max(1.,v),1e-3*v):
                            v=next(iter(rates.values()))
                        elif rates:trace.split_speeds.append((members[ident],frame,next(iter(rates.values()))*gain,v*gain))
                        rates[out]=v
                        trace.points[ident,round(v,6)]=(v*gain,members[ident])
                        controls=[]
                        for i,(j,times,_) in live.items():
                            if times[0 if out else -1]!=frame:continue
                            keys=by_index[i].keyframe_points
                            p,q=keys[j],keys[j+1]
                            if p.interpolation!='BEZIER':continue
                            u,h=(p,p.handle_right) if out else (q,q.handle_left)
                            dist=abs(q.co.y-p.co.y)
                            if not dist and abs(h.y-u.co.y)<1e-7*max(1.,abs(u.co.y)):continue
                            fraction=speed_influence(q.co.x-p.co.x,dist,h.x-frame,h.y-u.co.y)
                            controls.append((-dist,i,j,fraction,u.handle_right_type if out else u.handle_left_type))
                        if not controls:continue
                        # A common influence grip shows the axis that travels
                        # furthest, throughout the gesture even when speeds cross.
                        controls.sort()
                        influence=controls[0][3]
                        pad,travel=speed_ruler(X(end)-X(start))
                        x=X(frame)+(1 if out else -1)*(pad+influence*travel)
                        if not L<x<R:continue
                        cmd='speedout' if out else 'speedin'
                        trace.group_handles[cmd,slot]=([(i,j) for _,i,j,_,_ in controls],travel,v)
                        trace.handles.append((X(frame),v*gain,x,v*gain,(cmd,slot,name,ci),influence,controls[0][4],tuple(members)))
            for name,ci,fc in singles:
                keys=fc.keyframe_points
                channel=(name,fc.data_path,fc.array_index)
                gain=gains.get(channel[:2],1.)
                ink=g_inks.get(channel[:2]) or graph_ink(s.objects[name],fc,g_mode,g_axes)
                trace=cache.track(name,channel[1],ci,((name,ci,fc),),ink,gain)
                if trace is None:continue
                speed_sides={}
                intervals=trace.intervals
                previous=cache.previous_intervals
                # Native value curves extend beyond their first and last keys.
                # Extensions are visual only: they are not editable segments.
                if g_mode==1 and keys and not fc.modifiers:
                    left,right=g_left,g_left+g_length
                    for a,b in ((left,min(right,keys[0].co.x)),(max(left,keys[-1].co.x),right)):
                        if b>a:
                            va,vb=fc.evaluate(a)*gain,fc.evaluate(b)*gain
                            trace.extensions.append((a,va,b,vb,ink))
                            if a==left and b==right:trace.samples.extend((va,vb))
                def endpoint(j,frame,v):
                    if L+5<X(frame)<R-5:
                        ident=(*channel,frame)
                        if g_mode==2:
                            if ident in speed_sides and abs(speed_sides[ident]-v)>1.e-6:
                                trace.split_speeds.append((('key',name,ci,j,False),frame,speed_sides[ident],v))
                            speed_sides[ident]=v
                        trace.points[ident,round(v,6)]=(v,('key',name,ci,j,False))
                        if joinable(keys,j):
                            trace.connections['key',name,ci,j,False]=continuous(keys[j]) or (g_mode==2 and cornered(keys[j]))
                        trace.samples.append(v)
                if len(keys)==1:
                    endpoint(0,keys[0].co.x,keys[0].co.y*gain if g_mode==1 else 0.)
                for j in visible_keys(keys,g_left,g_left+g_length,segments=True):
                    p,q=keys[j],keys[j+1]
                    start,end=p.co.x,q.co.x
                    if end<g_left or start>g_left+g_length or end<=start:continue
                    interval=previous and previous.get(j)
                    if not interval:
                        # Compute the width without subtracting two translated
                        # screen coordinates. Its density stays fixed while panning.
                        width=(end-start)*pitch*unit
                        interval=scalar_interval(fc,keys,j,p,q,fps,g_mode==2,width,(top-84)*unit,gain)
                    if intervals is not None:intervals[j]=interval
                    times,vals,link,grips=interval
                    if start<g_left or end>g_left+g_length:
                        # Do not let offscreen peaks of neighboring intervals
                        # compress the visible curve when framing a selection.
                        trace.samples.extend(visible_values(times,vals,X,L,R))
                    else:trace.samples.extend(vals)
                    v0,v1=vals[0],vals[-1]
                    # Both endpoint samples derive from float32 handles.
                    # Aligned tangents share one pick target and ordinate.
                    if link:
                        last=speed_sides.get((*channel,start),v0)
                        if link=='ALIGNED' or abs(last-v0)<=2e-3*max(last,v0):v0=last
                        if v0!=vals[0]:vals=[v0,*vals[1:]]
                    endpoint(j,start,v0)
                    endpoint(j+1,end,v1)
                    selected=(*channel,start) in g_marked and (*channel,end) in g_marked
                    current=(name,ci)==active
                    trace.lines.append((name,ci,j,ink,times,vals,selected or (not g_marked and current and j==self.key)))
                    if not grips:continue
                    if g_mode==2:pad,travel=speed_ruler(X(end)-X(start))
                    for side,(hx,height,influence,kind) in enumerate(grips):
                        frame,v,cmd=(end,v1,'in') if side else (start,v0,'out')
                        ux=X(frame)
                        if not L<ux<R:continue
                        if g_mode==2:
                            cmd='speed'+cmd
                            x=ux+(-1 if side else 1)*(pad+influence*travel)
                            height=v
                        else:x=X(hx)
                        if not L<x<R:continue
                        trace.samples.append(height)
                        trace.handles.append((ux,v,x,height,(cmd,j,name,ci),influence,kind,((*channel,frame),)))
            data=cache.collect(preview)
            samples,handles=data.samples,data.handles
            connections=data.connections
            split_speeds,extensions=data.split_speeds,data.extensions
            grouped_ids=data.grouped_ids
            self.group_rates,self.group_handles,self.group_segments=data.group_rates,data.group_handles,data.group_segments
            def limit_hint():
                if self.pool_full and self.graph_pool:txt(L+18,top-18,'曲线太多，只显示前面一部分，可以少选几层或单独点属性',DIM,13,R-L-24)
            limit_hint()
            if not tracks:
                txt(L+18,top-34,'所选属性没有关键帧' if self.picked else '请选择有关键帧的图层或属性',DIM,13,R-L-24)
            elif not samples:txt(L+18,top-34,'关键帧在可见范围外，可用「图层 → 适配」',DIM)
            if tracks:
                # A height set by wheel or hand belongs to the curves it was set on.
                shown=preview.shown if preview else {(name,fc.data_path,fc.array_index) for name,_,fc in tracks}
                if not self.lock_height:self.height_fixed=False
                elif shown!=self.shown_curves and self.shown_curves and not (self.height_fixed or self.graph_press or g_drag):self.lock_height=None
                self.shown_curves=shown
                self.graph_press=False
            if samples:
                lo,hi=min(samples),max(samples)
                # F deliberately frames both axes. Respect its selected range until
                # the user changes time range, property or selects a new interval.
                if self.smart_fit and self.fitted():
                    view=self.speed_view if g_mode==2 else self.value_view
                    if view[0]!=self.graph_scope or (g_marked and not g_drag and self.fit_marks!=g_marked):
                        self.speed_view=self.value_view=None
                elif self.smart_fit:self.speed_view=self.value_view=None
                smart=self.smart_fit and not self.lock_height and not self.fitted()
                observed=lo,hi
                if g_mode==2:lo=0.
                if hi-lo<1e-5:
                    hi+=1
                    if g_mode==1:lo-=1
                gesture=self.key_drag or self.handle_drag
                if gesture and gesture.range:lo,hi=gesture.range
                elif g_drag and g_drag[0][0]=='key' and self.press_range:
                    # Isolating one axis on press must not move the grabbed
                    # point before the first mouse-move event.
                    lo,hi=self.press_range
                elif self.lock_height and self.lock_height[0]==g_mode:
                    lo,hi=self.lock_height[1:]
                elif smart:
                    frame=self.framing
                    if g_drag and g_drag[0][0] in ('marquee','graph_press') and frame.current:
                        lo,hi=frame.current
                    else:
                        choice=frozenset(g_marked)
                        if choice!=frame.implicit:frame.implicit=None
                        if choice and not frame.implicit:
                            channels={(n,i):(n,path,-1 if (n,path) in bundles else axis)
                                      for (n,i),(path,axis) in track_ids.items()}
                            local=graph_view.selected_range(cache.traces,channels,bundles,choice,g_left,g_left+g_length)
                            if local:observed=local
                        goal=graph_view.frame_range(*observed,g_mode==2,self.graph_fill,top,bottom)
                        scope=(g_mode,shown,g_left,g_length,top,bottom,self.graph_fill)
                        if choice!=frame.selection:frame.pointer=(mouse_x,mouse_y)
                        lo,hi=frame.fit(scope,choice,goal)
                        if frame.origin:
                            if fit and not g_drag:frame.layer_page=self.graph_page
                            if not bpy.app.timers.is_registered(fit_redraw):
                                bpy.app.timers.register(fit_redraw,first_interval=1/144)
                elif g_mode==1 and self.value_view:
                    scope,left,length,base,ceiling,*kind=self.value_view
                    scale=max(1,top-84)/(ceiling-base)
                    valid=scope==self.graph_scope and left==g_left and length==self.length
                    if valid and kind==['fit']:
                        if self.refit(s,tracks):lo,hi=self.value_view[3:5]
                    elif (valid and 58+(lo-base)*scale>=bottom+8 and 58+(hi-base)*scale<=top-8
                            and (kind!=['drag'] or hi-lo>=.7*(ceiling-base))):
                        lo,hi=base,ceiling
                    else:self.value_view=None
                elif self.speed_view:
                    # Keep the drag scale while the curve still fills it. Small
                    # edits stay put, a curve that outgrew the view is refitted.
                    scope,left,length,ceiling,kind=self.speed_view
                    valid=g_mode==2 and scope==self.graph_scope and left==g_left and length==self.length
                    if valid and kind=='fit':
                        if self.refit(s,tracks):hi=self.speed_view[3]
                    elif valid and hi*max(1,top-84)<=ceiling*(top-64) and hi>=.7*ceiling:hi=ceiling
                    else:self.speed_view=None
                if smart and g_drag:self.framing.hold((lo,hi))
                self.scale=max(1,top-84)/(hi-lo)
                self.low=lo
                self.graph_range=(g_mode,lo,hi)
                rise=self.scale
                Y=lambda v:58+(v-lo)*rise
                units=preview.units if preview else {(factor(fc.data_path,fc.array_index,s.objects[n]),fc.data_path==spatial.PATH) for n,_,fc in tracks}
                if handle and not preview:
                    handle.preview=graph_view.HandlePreview(handle_scope,tracks,cache,handle.properties,shown,units,
                                                          key_move.moving if key_move else ())
                multiple,progress=next(iter(units)) if not self.gains and len(units)==1 and (g_mode==1 or all(p for _,p in units)) else (1,False)
                suffix=('%/s' if g_mode==2 else '%') if progress else '%' if multiple==100 else '°' if multiple>1 else ''

            def draw_plot(tile=None):
                nonlocal handles,viewport,overflow,tooltip
                if tile:
                    # Composite dense strokes against the same grid as a
                    # regular paint, avoiding accumulated transparent edges.
                    box(L,bottom,R-L,top-bottom,BG)
                    box(L,bottom,min(R,X(s.frame_start))-L,top-bottom,'outside')
                    box(max(L,X(s.frame_end+1)),bottom,R-max(L,X(s.frame_end+1)),top-bottom,'outside')
                    draw_grid()
                    limit_hint()
                # Keep labels on clean steps while panning, not on sampled extrema.
                spacing=56*multiple/self.scale
                base=10**math.floor(math.log10(spacing))
                step=next(k*base for k in (1,2,5,10) if k*base>=spacing)/multiple
                first=math.ceil((lo+(bottom+1-58)/self.scale)/step)
                if not gesture:self.ticks=[Y(i*step) for i in range(first,first+int((top-bottom)/(self.scale*step))+2)]
                for i in range(first,first+int((top-bottom)/(self.scale*step))+2):
                    v=i*step
                    gy=Y(v)
                    if gy>top-1:break
                    box(L,gy,R-L,1/unit,'graphgrid' if i else 'head')
                    if gy<top-16:
                        tick=('%.5g'%(v*multiple))+suffix
                        blf.size(font,round(11*unit))
                        end=L+11+blf.dimensions(font,tick)[0]/unit
                        if tile:tile.labels.append((L+4,end,gy))
                        if L+4<X(t+s.frame_subframe)<end:cursor_gaps.append((gy,gy+15))
                        txt(L+7,gy+3,tick,'label',12)
                if gesture and gesture.changed:
                    for prior in self.ghost:line(prior,fade('label',.26),1.)
                for a,va,b,vb,ink in extensions:
                    for part in clipped_lines([(X(a),Y(va)),(X(b),Y(vb))],bottom+1,top-1):
                        smooth_line(part,ink,1.)
                transform=(g_left,g_length,L,R,lo,rise,bottom,top)
                project_line=graph_projector(transform)
                def path_batch(paths):
                    if len(paths)==1:return line_batch(tuple(paths[0]),unit)
                    # LINES never bridges a clipped gap or two disjoint intervals.
                    verts=[]
                    for part in paths:
                        x,y=part[0]
                        prev=(x*unit,y*unit,0.)
                        for x,y in part[1:]:
                            point=(x*unit,y*unit,0.)
                            verts.append(prev)
                            verts.append(point)
                            prev=point
                    return batch_for_shader(pen,'LINES',{'pos':verts})
                show_peak=g_mode==2 and (self.speed_view or gesture and gesture.changed)
                self._segments=None
                def draw_trace(trace,accelerate):
                    nonlocal overflow
                    trace.project(transform,project_line)
                    if not trace.lines:
                        trace.paths()
                        return
                    name,ci,_,ink=trace.lines[0][:4]
                    lit=(name,ci)==spotlight
                    highlight=False
                    if hot and hot[0] in ('group','property_space','value','channel_value','channel') and name==hot[1]:
                        track=track_ids.get((name,ci))
                        highlight=track and track[0]==hot[2] and (len(hot)<4 or hot[3] in (-1,track[1]))
                    hover_index=hot[3] if hot and hot[:3]==('curve',name,ci) else None
                    if accelerate and hover_index is None:
                        local=nav and max(abs(X(trace.lines[0][4][0])),abs(X(trace.lines[-1][4][-1])))*unit<32768
                        strip=trace.zoom_strip(nav.strips,X,path_batch) if local else trace.value_strip(strip_columns,path_batch)
                        if strip:
                            origin,anchor,low,high,runs=strip
                            y0,y1=Y(low),Y(high)
                            if y0>top-1 or y1<bottom+1:return
                            # Float buffers are local to the trace. Fall back to
                            # double-precision clipping for extreme magnification.
                            if max(abs(y0),abs(y1))*unit<65536 and not (show_peak and y1>top+1):
                                with gpu.matrix.push_pop():
                                    gpu.matrix.translate((X(origin)*unit if local else 0.,Y(anchor)*unit,0.))
                                    gpu.matrix.scale((pitch if local else 1.,rise,1.))
                                    for bold,batch in runs:
                                        color=fade(ink,.36) if spotlight and not lit and not bold else ink
                                        stroke_batch(batch,color,1.36 if lit or bold or highlight else .95)
                                return
                    if not trace.paths():return
                    peak=trace.peak
                    if show_peak and peak[1]>top+1 and (not overflow or peak[1]>overflow[1]):overflow=peak
                    for bold,hovered,batch in trace.strokes_for(hover_index,path_batch):
                        color=fade(ink,.36) if spotlight and not lit and not bold else ink
                        stroke_batch(batch,color,1.85 if hovered else 1.36 if lit or bold or highlight else .95)
                if len(cache.traces)>=8:
                    original=viewport
                    edges=(self.pad+round(L*unit),self.pad+round(R*unit)) if nav else None
                    with plot_viewport(bottom,top,unit,edges) as viewport:
                        for trace in cache.traces:draw_trace(trace,True)
                    viewport=original
                else:
                    for trace in cache.traces:draw_trace(trace,False)
                for meta,frame,a,b in split_speeds:
                    px=X(frame)
                    speed_rows[meta]=(Y(a),Y(b))
                    y1,y2=sorted(speed_rows[meta])
                    if min(top-1,y2)-max(bottom+1,y1)>1:
                        line([(px,max(bottom+1,y1)),(px,min(top-1,y2))],fade('curve',.65),1.)
                # Draw selected tangents last and use the same preview as the key dots.
                selection=self.box_preview if action and action[0]=='marquee' and self.box_preview is not None else g_marked
                if crowded:
                    handles=[h for trace in cache.traces if boxing or not trace.background or trace.row==spotlight
                             for h in trace.handles if not selection.isdisjoint(h[-1]) or g_drag and g_drag[0]==h[4]]
                else:handles.sort(key=lambda h:not selection.isdisjoint(h[-1]))
                def circles(centers,size,col,border=0.):
                    if not getattr(self,'dot_batches',None):self.dot_batches=graph_dot_batches()
                    shader,disks=self.dot_batches
                    old=gpu.state.blend_get()
                    try:
                        gpu.state.blend_set('ALPHA')
                        shader.bind()
                        shader.uniform_float('mvp',projection)
                        shader.uniform_float('radius',size*unit/2)
                        shader.uniform_float('border',border*unit)
                        shader.uniform_float('ink',rgb(col))
                        for i in range(0,len(centers),256):
                            disks(tuple(centers[i:i+256]),unit).draw(shader)
                    finally:gpu.state.blend_set(old)
                # A marquee can expose hundreds of same-style handles.
                # Batch their wires and rings, but keep individual hit targets.
                wires=[]
                tips=[]
                grip_style=None
                def flush_grips():
                    if not tips:return
                    ink,width,col=grip_style
                    if wires:stroke_batch(path_batch(wires),ink,.75)
                    circles(tips,width,col,1.55)
                    wires.clear()
                    tips.clear()
                batch_grips=crowded and len(handles)>=32
                grip_size=max(6,style.common.curves.handle_vertex_size+1)
                for ux,v,x,height,meta,influence,handle_type,ids in handles:
                    cmd,j=meta[:2]
                    selected=not selection.isdisjoint(ids)
                    grabbed=g_drag and g_drag[0]==meta
                    if selected:self.grip_ids[meta]=tuple(ids)
                    y=Y(height)
                    if influence is None:
                        gx,gy=value_grip(x-ux,y-Y(v),1 if cmd=='out' else -1)
                        x,y=ux+gx,Y(v)+gy
                        if not L<x<R:continue
                    if not bottom+4<=y<=top-4:continue
                    lit=grabbed or hot==meta
                    if lit:flush_grips()
                    if tile:tile.tips.append((x,y))
                    if abs(x-X(t))<=6:cursor_gaps.append((y-6,y+6))
                    if grabbed and self.handle_drag.changed:
                        guides(x,y if influence is None else None)
                    wire=('wire_sel_' if lit or selected else 'wire_')+handle_type
                    size=grip_size+(2 if lit else 0)
                    muted=spotlight and meta[2:]!=spotlight and not selected
                    if muted:wire=fade(wire,.42)
                    rim='graph_active' if lit else 'handle_selected' if selected else fade('label',.78) if meta[2:]==spotlight else 'handle_vertex'
                    if muted:rim=fade(rim,.55)
                    if batch_grips and not lit:
                        if grip_style!=(wire,size,rim):
                            flush_grips()
                            grip_style=wire,size,rim
                        wires.extend(clipped_lines([(ux,Y(v)),(x,y)],bottom+1,top-1))
                        tips.append((x,y))
                    else:
                        for part in clipped_lines([(ux,Y(v)),(x,y)],bottom+1,top-1):line(part,wire,.75)
                        stamp(x,y,size,size,size/2,(0.,0.,0.,0.),1.55,rim)
                    if influence is not None:
                        if grabbed:
                            label='影响 %.1f%%'%(100*influence)
                            if influence>.00101:label+='    速度 %.4g'%v
                            if influence<=.00101:label+=' · 拖圆点移帧'
                            elif self.handle_drag.loosened and not getattr(self.handle_drag,'over',0):label+='    旁边那段没有动，这里连不上'
                            if self.handle_drag.mirrored:label+='    两边一样'
                    elif grabbed:
                        fc=self.handle_drag.fc
                        k=fc.keyframe_points[j if cmd=='out' else j+1]
                        actual=k.handle_right if cmd=='out' else k.handle_left
                        mult=factor(fc.data_path,fc.array_index,s.objects[meta[2]])
                        label='%.2f f    %.5g%s'%(actual.x,actual.y*mult,'%' if mult==100 or fc.data_path==spatial.PATH else '°' if mult>1 else '')
                        if self.handle_drag.angle is not None:label='角度 %d°    '%self.handle_drag.angle+label
                        if self.handle_drag.mirrored:label+='    两边镜像'
                    if grabbed:
                        if isinstance(self.handle_drag,GripGroup):label+='   ×'+str(len(self.handle_drag.grips))
                        if self.handle_drag.precise:label+='   ×0.1'
                        tooltip=hint(x,y,label)
                    hit(x-9,y-9,18,18,*meta)
                flush_grips()
                # Coincident endpoints still identify separate animation channels.
                stacks={}
                # Retiming moves the entire key. Speed editing highlights only the picked side.
                picks=self.box_speeds if boxing and self.box_preview is not None else self.speed_picks
                if picks and self.key_drag and self.key_drag.last[0]:
                    picks=self.shifted_picks(self.key_drag.last[0],self.key_drag)
                size=max(4,style.graph_editor.vertex_size)
                muted_dot=fade('graph_vertex',.48)
                pending_dots=[]
                pending_color=None
                def flush_dots():
                    if not pending_dots:return
                    if len(pending_dots)<8:
                        for x,y in pending_dots:dot(x,y,size/2,pending_color)
                    else:circles(pending_dots,size,pending_color)
                    pending_dots.clear()
                for ident,item in cache.points(g_marked,crowded and not boxing):
                    if ident is None:
                        trace=item
                        trace.project_dots(X,Y,L,R,bottom,top)
                        if not trace.dots:continue
                        color=muted_dot if spotlight and trace.row!=spotlight else 'graph_vertex'
                        if pending_color!=color:flush_dots()
                        pending_color=color
                        pending_dots.extend(trace.centers)
                        hits.extend(trace.hits)
                        g_dots.extend(trace.dots)
                        continue
                    v,meta=item
                    x,y=X(ident[-1]),Y(v)
                    if not g_drag and ident in g_marked:
                        stacks.setdefault((ident[-1],round(y)),set()).add(ident)
                    ids=grouped_ids.get(ident,{ident})
                    if meta in connections and not ids.isdisjoint(g_marked):self.junctions[meta]=connections[meta]
                    if not bottom+5<=y<=top-5:continue
                    if not L+5<x<R-5:continue
                    lit=self.chosen(ids,x,y) if boxing else not ids.isdisjoint(g_marked)
                    if lit and ident in picks and meta in speed_rows:
                        side=self.speed_side(meta,y)
                        if side is not None:lit=side==picks[ident]
                    hovered=hot==meta and hover(x,y,14,14)
                    color='graph_selected' if lit else 'graph_active' if hovered else 'graph_vertex'
                    if spotlight and meta[1:3]!=spotlight and not lit:color=fade(color,.48) if hovered else muted_dot
                    ringed=(connections.get(meta) and (lit or hovered or meta[1:3]==spotlight)
                            and (not crowded or hot==meta or not ids.isdisjoint(g_marked)))
                    if ringed or hovered or color!=pending_color:flush_dots()
                    if ringed:
                        stamp(x,y,size+5,size+5,(size+5)/2,(0.,0.,0.,0.),1.,'graph_selected' if lit else 'graph_active')
                    if hovered:dot(x,y,size/2+1,color)
                    else:
                        pending_color=color
                        pending_dots.append((x,y))
                    hit(x-7,y-7,14,14,*meta)
                    g_dots.append((x,y,ids,meta))
                flush_dots()
                if not g_drag:
                    for (frame,y),stack in stacks.items():
                        if len(stack)>1:
                            x=X(frame)
                            txt(x+9 if x<R-45 else x-36,y+6,'×'+str(len(stack)),'gold',12)
                return overflow

            if samples:
                if scrub and (not nav or nav.rows_only) and len(cache.traces)==len(cache.current):
                    plot_key=(tuple(cache.traces),self.graph_range,spotlight,self.key,multiple,suffix,
                              bool(self.speed_view),self.speed_picks.copy(),hot,
                              (mouse_x,mouse_y) if hot and hot[0]=='key' else None)
                    overflow=scrub.draw_plot(self,plot_key,draw_plot,unit,top,bottom,X(t+s.frame_subframe),X(t),cursor_gaps)
                else:draw_plot()
        if (self.mode and self.graph_tips and hot and hot[0] in ('curve','key')
                and self.tip_due and time.monotonic()>=self.tip_due and not ctx.screen.is_animation_playing):
            if hot[0]=='key':
                xy=min(((x,y) for x,y,_,meta in self.dots if meta==hot),
                       key=lambda pt:abs(mouse_y-pt[1]),default=None)
            else:xy=self.probe
            if xy and (hot[1],hot[2]) in track_ids and hasattr(self,'low'):
                x,y=xy
                path,a=track_ids[hot[1],hot[2]]
                merged=self.mode==2 and vector_property(s.objects[hot[1]],path,self.axes)
                label=next((lbl+(' '+axes[a] if len(axes)>1 and not merged else '') for p,lbl,axes in props(s.objects[hot[1]])
                            if p==path and (a==3 and has_opacity(s.objects[hot[1]]) if p=='color' else a<len(axes))),path)
                if label==path:
                    fc=next((fc for n,i,fc in tracks if (n,i)==hot[1:3]),None)
                    if fc:label=describe_channel(s.objects[hot[1]],fc)[0]
                mult=factor(path,a,s.objects[hot[1]])
                v=(self.low+(y-58)/self.scale)*mult/self.gains.get((hot[1],path),1.)
                if len({n for n,_,_ in tracks})>1:label=hot[1]+' · '+translate(label)
                unit_text='%' if mult==100 or path==spatial.PATH else '°' if mult>1 else ''
                if self.mode==2:unit_text+='/s'
                frame=self.left+(x-L)*span_/(R-L)
                state=('  ·  '+translate('连续' if connections[hot] else '独立手柄')) if hot in connections else ''
                tooltip=hint(mouse_x,mouse_y,'%s   %g f   %.4g%s%s'%(label,round(frame,2),v,unit_text,state))
        if action and action[0]=='key' and self.key_drag:
            gesture=self.key_drag
            dt=gesture.last[0]
            frame=gesture.origin+dt
            # Choose the grabbed side at a key with split incoming/outgoing speed.
            target=min(((x,y) for x,y,_,meta in self.dots if meta==action),
                       key=lambda pt:abs(pt[1]-mouse_y),default=None)
            tx,ty=target or (X(frame),mouse_y)
            guides(tx,ty if self.mode else None)
            if gesture.changed:
                if not self.mode:
                    for orig in {key[3] for key in gesture.selection}:
                        px=X(orig)
                        if L+3<px<R-3:box(px-1,top-7,2,7,'muted')
                label='%g 帧   (%+g)'%(frame,dt)
                if self.snap_target is not None and abs(frame-self.snap_target)<.001 or self.snap_row is not None:label='吸附   '+label
                if target and self.mode:
                    v=self.low+(ty-58)/self.scale
                    label+=('    速度 %.4g%s'%(v*multiple,suffix) if self.mode==2 else '    数值 %.5g%s'%(v*multiple,suffix))
                tooltip=hint(tx,ty,label)
            if target and self.mode:dot(tx,ty,max(4,style.graph_editor.vertex_size)/2,'graph_active')
        if self.marked:
            for frame in {key[3] for key in self.marked}:
                px=X(frame)
                if L+3<px<R-3:rounded(px-2,top,4,3,'gold' if self.mode else 'timeline_selected',1.)
        if adjusting is not None:box(adjusting,0,1/unit,top,'guide')
        dragging_divider=self.drag and self.drag[0][0]=='divider'
        if dragging_divider or self.divider_cursor:
            box(L-1.5,0,3,H,'cursor')
        else:
            box(L-1,0,1,H,'edge')
        grip='highlight' if dragging_divider or self.divider_cursor else 'tick'
        rounded(L-1.5,H*.5-14,3,28,grip,1.5)
        if L<X(t+s.frame_subframe)<R:
            # Keep the playhead visible except through a grip or key itself.
            head=X(t+s.frame_subframe)
            cursor_gaps.extend((cy-7,cy+7) for cx,cy,_,_ in self.dots if abs(cx-head)<=7)
            y0=0
            for lo,hi in sorted(cursor_gaps):
                if lo>y0:box(head-.55,y0,1.1,lo-y0,'head')
                y0=max(y0,hi)
            box(head-.55,y0,1.1,rail-y0,'head')
            if L+6<=head<=R-6:
                rounded(head-5.5,rail+3,11,4,'head',1.)
                points=[(head-5.5,rail+4),(head,rail-2),(head+5.5,rail+4)]
                sh.bind()
                sh.uniform_float('color',rgb('head'))
                batch_for_shader(sh,'TRIS',{'pos':[(x*unit,y*unit) for x,y in points]}).draw(sh)
                line(points,'head',1.)
        if self.drag and self.drag[0][0] in ('marquee','blank'):
            _,x0,y0=self.drag
            mx,my=self.mouse
            # The press determines what to select. The divider must not clip
            # the marquee when the pointer crosses into the other pane.
            mx=max(0,min(R,mx))
            my=max(bottom,min(top,my))
            x1,x2=sorted((round(x0*unit),round(mx*unit)))
            y1,y2=sorted((round(y0*unit),round(my*unit)))
            if max(x2-x1,y2-y1)>=3:
                stamp((x1+x2)/(2*unit),(y1+y2)/(2*unit),max(1,x2-x1)/unit,max(1,y2-y1)/unit,
                      0,fade('highlight',.055),edge=fade('highlight',.94),kind=(-4,0))

        if action and action[0]=='stack' and self.drop_line is not None:
            if self.drop_folder is None:box(0,self.drop_line-1,L if self.mode else R,2,'guide')
            if self.drop_label:tooltip=hint(self.mouse[0],self.mouse[1],self.drop_label,0)
        if self.drag and self.drag[0][0] in ('link','matte_link'):
            (binding,source),ox,oy=self.drag
            mx,my=self.mouse
            target=self.drop_target(mx,my)
            if binding=='matte_link' and target and s.objects[target].type!='MESH':target=None
            if target and target!=source:
                a,b=next((a,b) for a,b,n in self.layer_rows if n==target)
                smooth_line([(1,a),(L-1,a),(L-1,b),(1,b),(1,a)],'gold',1.3)
            if abs(mx-ox)+abs(my-oy)>1:
                smooth_line([(ox,oy),(mx,my)],'gold',1.45)
                dot(mx,my,3,'gold')
                if target and target!=source:tooltip=hint(mx,my,('遮罩   ' if binding=='matte_link' else '绑定到   ')+target,0)
        if overflow:
            # Preserve the drag scale; report an offscreen peak without
            # rescaling the graph underneath the pointer.
            px,py=overflow
            px=max(L+66,min(self.R-66,px))
            if not tooltip or tooltip[1]+27<top-26 or abs(tooltip[0]+tooltip[2]/2-px)>tooltip[2]/2+65:
                stamp(px,top-14,122,20,4,'floating',.9,'seam')
                centered(px,top-14,'峰值  %.4g  ↑'%(self.low+(py-58)/self.scale),'guide',13)
        if self.notice:
            until,message=self.notice
            if time.monotonic()>=until:self.notice=None
            elif not self.drag and not self.popup and not tooltip and not ctx.screen.is_animation_playing:
                tooltip=hint(R-8,bottom+1,message,0)
        if self.drag_warning:
            until,x,y,message=self.drag_warning
            if time.monotonic()<until:tooltip=hint(x,y,message,0)
            else:self.drag_warning=None
        self.feedback_label=tooltip[3] if tooltip else ''
        if tooltip:
            tx,ty,width,label=tooltip
            blf.size(font,round(11*unit))
            width=min(W-12,max(width,blf.dimensions(font,translate(label))[0]/unit+20))
            ty=max(3,min(ty,top-25))
            tx=max(5,min(tx,(R if ty+24<self.toolbox.floor or ty>top else self.R)-width-5))
            stamp(tx+width/2,ty+11,width,22,3,'floating',1/unit,'tip_edge')
            centered(tx+width/2,ty+11,label,'tip_text',13)
        for j,n,ed in panels:
            upper=min(top,top-(j+1-self.scroll)*rh)
            lower=max(top-count*rh,top-(j+1+n-self.scroll)*rh)
            if upper>lower:ed.draw(L,R,upper,lower,rh,unit,font,box,txt,line,hit,centered,cols.start,dot,ctx,self)
        if R<W:
            box(R,0,W-R,top,SIDE)
            box(R,0,1/unit,top,'edge')
            if self.gutter:
                thumb,size=self.scroll_thumb()
                held=action and action[0]=='scroll'
                stamp((R+W)/2,thumb+size/2,8 if held or hot==('scroll',) else 6,size,4,
                      fade(FG,.62 if held else .46 if hot==('scroll',) else .28))
        if self.drag and self.drag[0][0] in ('expr','code_drag'):
            item,ox,oy=self.drag
            mx,my=self.mouse
            hovered=self.pick_at(mx,my)
            target=fx.row(hovered)
            if not target and hovered and hovered[0] in ('select','move','parent_field','link'):
                for ax,ay,aw,ah,meta in self.hit:
                    if meta==hovered:stamp(ax+aw/2,ay+ah/2,aw,ah-2,2,fade('guide',.18),1,'guide')
            if target and target!=item[1:]:
                for ax,ay,aw,ah,hit_id in reversed(self.hit):
                    if ax<=mx<ax+aw and ay<=my<ay+ah and fx.row(hit_id)==target:
                        stamp(ax+aw/2,ay+ah/2,aw,ah-2,2,'guide',.24,'guide')
                        break
            if math.hypot(mx-ox,my-oy)>2:
                smooth_line([(ox,oy),(mx,my)],'guide',1.36)
                dot(mx,my,2.6,'guide')
        ed=self.editor
        if not self.mode and ed and ed.focus and ed.suggestions and getattr(ed,'caret',None) and not self.popup:
            px,py=ed.caret
            px=min(R-235,max(L,px))
            py=max(20*len(ed.suggestions)+3,py-12)
            menu_surface(stamp,px-3,py-len(ed.suggestions)*20-3,236,len(ed.suggestions)*20+6,unit)
            for k,v in enumerate(ed.suggestions):
                yy=py-20*(k+1)
                active_suggestion=k==ed.suggest_index or px<=mouse_x<px+230 and yy<=mouse_y<yy+20
                if active_suggestion:rounded(px,yy,230,20,'menu_hover',2)
                txt(px+6,yy+5,v,'menu_active' if active_suggestion else 'menu_text',13,215)
                hit(px,yy,230,20,'code_suggestion',k,ed.token)
        ui.layer_icon=layer_icon
        paint_handle_shelf(self,ui,top,scrub or preview)
        self.tip_rect=None
        self.tip_text=''
        if (self.tip_due and time.monotonic()>=self.tip_due and not self.drag and not self.popup
                and not ctx.screen.is_animation_playing and not self.number_edit and not self.renaming):
            tip=interaction.tip_for(self.hot)
            if tip and self.pick_at(*self.mouse)==self.hot:
                mx,my=self.mouse
                for ax,ay,aw,ah,item in reversed(self.hit):
                    if item!=self.hot or not ay<=my<ay+ah:continue
                    title,detail=map(translate,tip)
                    blf.size(font,round(11*unit))
                    width=min(W-12,20+max(blf.dimensions(font,t)[0]/unit for t in (title,detail)))
                    tx=max(6,min(mx+10,W-width-6))
                    ty=ay-51 if ay>=56 else ay+ah+7
                    if width>32 and 5<=ty<=H-49:
                        self.tip_rect=(tx,ty,width,44)
                        self.tip_text=title+' · '+detail
                        stamp(tx+width/2,ty+22,width,44,4,'floating',1/unit,'tip_edge')
                        txt(tx+10,ty+26,title,'tip_text',13,width-18,literal=True)
                        txt(tx+10,ty+9,detail,fade('tip_text',.88),13,width-18,literal=True)
                    break
        self.pop_hits=[]
        if self.popup:
            kind,name,x,y=self.popup
            if kind=='bright':
                name.paint(self,x,y,self.full,H,unit,font,stamp,txt,line,dot)
                return
            ob=s.objects.get(name)
            if ob is None:
                self.popup=None
                return
            def choice(x,y,w,h,value):
                self.pop_hits.append((x,y,w,h,value))
                mx,my=self.mouse
                return x<=mx<x+w and y<=my<y+h
            if kind=='pivot':
                pitch=min(28,(H-14)/3)
                w,h=204,3*pitch+8
                x=max(4,min(W-w-4,x-18))
                y=max(3,min(H-h-3,y-h))
                menu_surface(stamp,x,y,w,h,unit)
                plane=getattr(self,'pivot_plane','XZ')
                for j,(key,label) in enumerate((('XZ','前视  XZ'),('XY','顶视  XY'),('YZ','侧视  YZ'))):
                    yy=y+4+(2-j)*pitch
                    lit=choice(x+4,yy,89,pitch,key)
                    if lit or key==plane:rounded(x+4,yy,89,pitch-1,'menu_hover' if lit else 'menu_choice')
                    centered(x+48,yy+pitch/2,label,'menu_active' if lit else 'menu_text')
                for i in range(9):
                    xx=x+101+(i%3)*33
                    yy=y+4+(2-i//3)*pitch
                    lit=choice(xx,yy,33,pitch,i)
                    stamp(xx+16,yy+pitch/2,30,pitch-2,3,'menu_hover' if lit else 'menu_button')
                    dot(xx+16+4*(i%3-1),yy+pitch/2+3*(1-i//3),3,'menu_active' if lit else 'menu_text')
            elif kind=='label':
                # In short docked timelines use a swatch grid instead of
                # clipping a tall menu or making users scroll for a color.
                columns=2 if H>=350 else 4 if H>=196 else 7 if H>=122 else 14
                named=columns<=4
                rows_n=math.ceil(len(LABELS)/columns)
                pitch=min(22,(H-42)/rows_n)
                cell={2:124,4:100,7:40,14:26}[columns]
                w=columns*cell+10
                h=rows_n*pitch+34
                field=next((v for v in self.hit if v[-1]==('label',name)),None)
                if field:x,y=field[0],field[1]
                x=max(4,min(x,W-w-4))
                y=max(4,min(H-h-4,y-h if y>=h+4 or y+rh+h>H-4 else y+rh))
                menu_surface(stamp,x,y,w,h,unit)
                for j,(title,value) in enumerate((('选择同色图层','same'),('恢复默认颜色',0))):
                    xx=x+5+j*cell*columns/2
                    yy=y+h-25
                    ww=cell*columns/2
                    lit=choice(xx,yy,ww,22,value)
                    if lit:rounded(xx,yy,ww,22,'menu_hover')
                    centered(xx+ww/2,yy+11,title,'menu_active' if lit else 'menu_text')
                box(x+8,y+h-28,w-16,1/unit,'menu_rule')
                for idx,k in enumerate(LABEL_ORDER):
                    if named:j,i=divmod(idx,rows_n)
                    else:i,j=divmod(idx,columns)
                    xx=x+5+j*cell
                    yy=y+5+(rows_n-1-i)*pitch
                    lit=choice(xx,yy,cell,pitch,k)
                    current=k==ob.pm_label
                    if lit:rounded(xx,yy,cell,pitch,'menu_hover')
                    color='menu_active' if lit else 'menu_text'
                    if named:
                        if current:dot(xx+9,yy+pitch/2,2.5,color)
                        box(xx+18,yy+pitch/2-7,14,14,LABELS[k-1])
                        txt(xx+40,yy+pitch/2-4.5,LABEL_NAMES[k-1],color,13)
                    else:
                        size=min(18,pitch-3)
                        stamp(xx+cell/2,yy+pitch/2,size,size,1,LABELS[k-1],1.5 if current else 0,color if current else None)
            else:
                excluded=set()
                for n in self.targets(ctx,name,True):
                    child=ctx.view_layer.objects[n]
                    excluded.update((child,*child.children_recursive))
                options=[('',True)]+[(o.name,o not in excluded) for o in motion.layer_order(ctx.view_layer.objects)]
                n=min(len(options),max(1,min(16,int((H-23)/23))))
                field=next((z for z in self.hit if z[-1]==('parent_field',name)),None)
                if field:
                    x=field[0]
                    y=field[1]+field[3]/2
                w=min(W-10,312)
                x=max(4,min(x,W-w-5))
                below,above=y-15,H-y-15
                upward=below<n*23+14 and above>below
                n=min(n,max(1,int(((above if upward else below)-14)/23)))
                self.pop_scroll=max(0,min(self.pop_scroll,len(options)-n))
                h=n*23+8+(6 if not self.pop_scroll else 0)
                y=max(5,min(H-h-5,y+10 if upward else y-h-10))
                menu_surface(stamp,x,y,w,h,unit)
                yy=y+h-4
                for k,(value,enabled) in enumerate(options[self.pop_scroll:self.pop_scroll+n],self.pop_scroll):
                    yy-=23
                    current=value==(ob.parent.name if ob.parent else '')
                    lit=enabled and choice(x+4,yy,w-8,23,value)
                    if lit:rounded(x+4,yy,w-8,22,'menu_hover')
                    col='menu_active' if lit else 'menu_text' if enabled else 'menu_dim'
                    if current:dot(x+15,yy+11,2.7,col)
                    txt(x+27,yy+6,(str(k)+'.  '+value) if k else '无父级',col,14,w-38,literal=bool(k))
                    if not k:
                        line([(x+10,yy-3),(x+w-10,yy-3)],'menu_rule',1)
                        yy-=6
                if n<len(options):
                    box(x+w-4,y+4+23*n*(1-(self.pop_scroll+n)/len(options)),2,23*n*n/len(options),'menu_muted')


    def drop_target(self,x,y):
        if 0<=x<self.L:
            return next((name for a,b,name in self.layer_rows if a<=y<b),None)
        if not self.mode:
            return next((arg[1] for a,b,w,h,arg in self.hit if arg[0]=='move' and a<=x<a+w and b<=y<b+h),None)

    def track_names(self,objects):
        # Session IDs survive rename and undo. Remap the UI, not the action data.
        names={o.session_uid:o.name for o in objects}
        changes={old:names[uid] for uid,old in self.layer_names.items() if uid in names and old!=names[uid]}
        self.layer_names=names
        if not changes:return
        def name(v):return changes.get(v,v)
        self.folded_expr={(name(n),p,i) for n,p,i in self.folded_expr}
        for ed in self.editors.values():ed.token=(name(ed.token[0]),*ed.token[1:])
        self.editors={ed.token:ed for ed in self.editors.values()}
        self.obj=name(self.obj)
        if isinstance(self.range_anchor,str):self.range_anchor=name(self.range_anchor)
        elif self.range_anchor:self.range_anchor=(name(self.range_anchor[0]),*self.range_anchor[1:])
        if self.key_anchor:self.key_anchor=(name(self.key_anchor[0]),*self.key_anchor[1:])
        self.layers=[name(v) for v in self.layers]
        self.picked=[(name(v),p,a) for v,p,a in self.picked]
        self.opened={name(v) for v in self.opened}
        self.peek={name(v) for v in self.peek}
        self.pinned={name(v) for v in self.pinned}
        self.extra={name(v) for v in self.extra}
        self.transform_closed={name(v) for v in self.transform_closed}
        self.filt={name(k):v for k,v in self.filt.items()}
        self.fx_open={(name(n),p):v for (n,p),v in self.fx_open.items()}
        self.fx_more={(name(n),p) for n,p in self.fx_more}
        for key in ('axes','marked','graph_scope','sections_closed'):
            setattr(self,key,{(name(v),*rest) for v,*rest in getattr(self,key)})

    def layer_edit(self,op,name,**kw):
        result=bpy.ops.pm.edit(cmd=op,name_id=name,**kw)
        if 'FINISHED' in result:
            bpy.ops.ed.undo_push(message='PotatoKey · '+op)
            self.redraw_views()

    def fold_editor(self,ed):
        if ed.error:return
        self.folded_expr.add(ed.token)
        self.editors.pop(ed.token,None)
        if self.editor is ed:self.editor=None

    def fold_expressions(self):
        if self.mode or not self.editors:return False
        for ed in list(self.editors.values()):self.fold_editor(ed)
        self.area.tag_redraw()
        return True

    def popup_event(self,e,x,y):
        if self.popup[0]=='bright':
            self.popup[1].event(self,bpy.context,e,x,y)
            self.area.tag_redraw()
            return
        if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
            self.pop_scroll+=-1 if e.type=='WHEELUPMOUSE' else 1
        elif e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
            self.popup=None
        elif e.type=='LEFTMOUSE' and e.value=='PRESS':
            kind,name,px,py=self.popup
            self.popup=None
            for a,b,w,h,value in self.pop_hits:
                if a<=x<a+w and b<=y<b+h:
                    if kind=='pivot':
                        if isinstance(value,str):
                            self.pivot_plane=value
                            self.popup=kind,name,px,py
                        else:self.command(bpy.context,'pivot:'+getattr(self,'pivot_plane','XZ')+':'+str(value))
                    elif kind=='label' and value=='same':
                        ctx=bpy.context
                        source=ctx.view_layer.objects.get(name)
                        if source:
                            matching=[n for n in self.filtered_layers if n!=name
                                      and (obj:=ctx.view_layer.objects.get(n)) and layer_color(obj)==layer_color(source)]
                            self.apply_layer_selection(ctx,matching+[name])
                    elif kind=='label':self.layer_edit('labels',name,delta=value,value=json.dumps(getattr(self,'label_targets',[name])))
                    else:self.parent_layers(bpy.context,name,value)
                    break
        self.area.tag_redraw()


    def chosen(self,ids,x,y):
        selected=bool(ids & self.marked)
        if not self.drag or self.drag[0][0]!='marquee':return selected
        if self.mode or isinstance(self.box_preview,set):
            return selected if self.box_preview is None else bool(ids & self.box_preview)
        if self.box_preview is not None:return False
        args,x0,y0=self.drag
        mx,my=self.mouse
        if min(x0,mx)<=x<=max(x0,mx) and min(y0,my)<=y<=max(y0,my):
            return args[1]!='remove'
        return selected and args[1]!='replace'

    def graph_channels(self,scene,channels,scan=animated):
        # An automatic preview must never select keys or change edit targets.
        # idx also serves as an editing cursor and may default to channel 0.
        active,layers,axes,mode=self.obj,self.layers,self.axes,self.mode
        pool=self.graph_pool
        requested={}
        for name,path,axis in self.picked or {k[:3] for k in self.marked}:
            requested.setdefault(name,set()).add((path,axis))
        named={(n,p) for n,ps in requested.items() for p,_ in ps}
        if not requested or not named<={row[:2] for row in pool}:pool=self.graph_pool=[]
        names=[] if requested else dict.fromkeys(([active] if active in layers else [])+list(layers))
        self.pool_full=self.pool_full and bool(pool)
        pooled=set(pool)
        for name in names:
            ob=scene.objects.get(name)
            if not ob:continue
            for fc in (channels if name==active else scan(ob)):
                path,axis=fc.data_path,fc.array_index
                if path in VIS or path=='color' and axis!=3:continue
                grouped=path=='color' or vector_property(ob,path,axes) or (ob.type=='LIGHT' and isinstance(fc,RelatedCurve)
                            and fc.owner==ob.data and fc.curve.data_path=='color')
                row=(name,path,-1 if grouped else axis)
                if row not in pooled:
                    pooled.add(row)
                    pool.append(row)
            self.pool_full=len(pool)>=GRAPH_LIMIT
            if self.pool_full:break
        if pool:
            # A key picked on one of these curves must not make the others go away.
            requested={}
            for name,path,axis in pool:requested.setdefault(name,set()).add((path,axis))
        if not requested and channels and self.obj:
            fc=next((c for c in channels if c.data_path==spatial.PATH),channels[0])
            path=fc.data_path
            obj=scene.objects[self.obj]
            grouped=vector_property(obj,path,self.axes) or (obj.type=='LIGHT' and isinstance(fc,RelatedCurve)
                        and fc.owner==obj.data and fc.curve.data_path=='color')
            requested[self.obj]={(path,-1 if grouped else fc.array_index)}
        scope=self.graph_scope=set()
        result=[]
        for name in sorted(requested):
            tokens=requested[name]
            ob=scene.objects.get(name)
            if not ob:continue
            local=channels if name==active else scan(ob)
            paths=set()
            for fc in local:
                path,axis=fc.data_path,fc.array_index
                if (path,axis) in tokens or ((path,-1) in tokens and (path!='color' or axis==3)):
                    scope.add((name,path,axis))
                    paths.add(path)
            if not paths:continue
            paths={p for p in paths if vector_property(ob,p,axes)}
            vectors={}
            for i,fc in enumerate(local):
                if fc.data_path in paths:
                    scope.add((name,fc.data_path,fc.array_index))
                    if mode==1:
                        vectors.setdefault(fc.data_path,[]).append((name,i,fc))
                        continue
                if (name,fc.data_path,fc.array_index) in scope:
                    result.append((name,i,fc))
            # A vector has no single signed ordinate. Show one real component
            # in Value mode. Clicking a numeric field switches that component.
            for path,items in vectors.items():
                axis=self.value_axes.get((name,path))
                track=next((item for item in items if item[2].array_index==axis),None)
                if not track:
                    def extent(item):
                        values=[p.co.y for p in item[2].keyframe_points]
                        return max(values)-min(values),-item[2].array_index
                    track=max(items,key=extent)
                    self.value_axes[name,path]=track[2].array_index
                if self.obj==name and (self.prop==path or any(i==self.idx for _,i,_ in items)) and self.idx!=track[1]:
                    self.idx=track[1]
                    self.key=max(0,sum(p.co.x<=scene.frame_current for p in track[2].keyframe_points)-1)
                result.append(track)
        focus=active,self.idx
        result.sort(key=lambda item:item[:2]==focus)
        if self.graph_solo and self.mode:
            n,path,axis=self.graph_solo
            solo=[row for row in result if row[0]==n and row[2].data_path==path and
                  (axis<0 or axis==row[2].array_index or vector_property(scene.objects[n],path,self.axes))]
            if solo:
                result=solo
                self.graph_scope={(n,path,fc.array_index) for _,_,fc in result}
            else:self.graph_solo=None
        return result

    def paint_curves(self,scene,tracks):
        shown=list(dict.fromkeys((n,fc.data_path) for n,_,fc in tracks))
        inks=self.curve_inks={}
        self.gains={}
        if len(shown)<2:return
        for k,row in enumerate(sorted(shown)):
            # Golden angle: neighbors in the list never get similar colors.
            inks[row]=(*colorsys.hsv_to_rgb((.77+k*.381966)%1,.5,.95),1.)
        units={row:factor(row[1],3 if row[1]=='color' else 1,scene.objects[row[0]]) for row in shown}
        # Degrees and percent, as in the list. Radians would lie flat beside positions.
        if len(set(units.values()))>1:self.gains=units

    def joined(self):
        return bool(self.junctions) and all(self.junctions.values())

    def smart_enabled(self):
        # A wheel/pan override holds the current view, not the user's preference.
        return self.smart_fit and not (self.height_fixed and self.lock_height)

    def fit_interval(self):
        """Resume from the actual visible range on a committed interval selection."""
        if not self.mode or not self.smart_enabled():return
        frame=self.framing
        if self.lock_height or self.fitted():
            if self.graph_range:frame.hold(self.graph_range[1:])
            self.lock_height=self.speed_view=self.value_view=None
        # A repeated box over exactly the same keys is an explicit request too.
        frame.implicit=frame.selection=None

    def graph_options(self,menu,*,context_menu=False):
        def entry(cmd,label,checked=None):
            icon='NONE' if checked is None else 'CHECKMARK' if checked else 'BLANK1'
            menu.operator('pm.command',text=label,icon=icon).cmd=cmd
        entry('smart_fit','智能适配    '+str(self.graph_fill)+'%',self.smart_enabled())
        sizes=menu.submenu('曲线显示高度')
        for value in (50,60,70,75,80,85,90):
            icon='CHECKMARK' if value==self.graph_fill else 'BLANK1'
            sizes.operator('pm.command',text=str(value)+'%',icon=icon).cmd='fill:'+str(value)
        menu.separator()
        entry('graph_solo','仅看当前曲线',bool(self.graph_solo))
        entry('batch_grips','联调选中手柄',self.batch_grips)
        if context_menu:
            entry('join_keys','平滑选中衔接点')
            entry('free_keys','断开选中衔接点')
        else:
            entry('toggle_join','连续速度（出速跟随入速）' if self.mode==2 else '连续手柄（对齐切线）',self.joined())

    def graph_option(self,ctx,op):
        if op=='toggle_join':op='free_keys' if self.joined() else 'join_keys'
        if op=='graph_options':
            self.open_menu(lambda menu,context:self.graph_options(menu.layout))
        elif op=='batch_grips':
            self.batch_grips=not self.batch_grips
            self.say('联调选中手柄' if self.batch_grips else '单独调节手柄')
        elif op in ('join_keys','free_keys'):
            targets=self.marked
            if self.mode==2:targets=linked_keys(ctx.scene,targets,self.axes)
            try:
                count=link_selection(ctx.scene,{k for k in targets if k[:3] in self.graph_scope},op=='join_keys',self.mode==2)
            except CHANNEL_ERRORS as exc:
                self.say(str(exc))
                return
            if not count:
                self.say('没有需要调整的中间关键帧')
                return
            self.loosen_height()
            self.sync_handle()
            bpy.ops.ed.undo_push(message='PotatoKey · '+('平滑选中衔接点' if op=='join_keys' else '断开选中衔接点'))
        else:
            if op=='graph_solo':
                if self.graph_solo:
                    self.graph_solo=None
                    if self.solo_keys:
                        original,visible=self.solo_keys
                        if self.marked==visible and original!=visible:
                            ready=self.keys_in_rows(ctx.scene,{k[:3] for k in original})
                            self.marked=original & ready
                        self.solo_keys=None
                else:
                    obj=ctx.scene.objects.get(self.obj)
                    tracks=animated(obj) if obj else []
                    if not 0<=self.idx<len(tracks):
                        self.say('请先选择一条曲线')
                        return
                    fc=tracks[self.idx]
                    path=fc.data_path
                    axis=-1 if vector_property(obj,path,self.axes) else fc.array_index
                    self.graph_solo=(self.obj,path,axis)
                    # No invisible targets for a move, delete or batch edit.
                    keep={k for k in self.marked if k[:2]==(self.obj,path) and (axis<0 or k[2]==axis)}
                    self.solo_keys=(self.marked.copy(),keep.copy())
                    self.marked=keep
            else:
                if op.startswith('fill:'):
                    self.graph_fill=layout_setting(ctx.preferences,'graph_fill',int(op[5:]))
                self.smart_fit=layout_setting(ctx.preferences,'smart_fit',op!='smart_fit' or not self.smart_enabled())
            self.framing=graph_view.Framing()
            self.speed_view=self.value_view=None
            if self.smart_fit or op=='graph_solo':
                self.lock_height=None
                self.height_fixed=False
        self.area.tag_redraw()

    def fit_keys(self,scene):
        # Frame the selected keys only, otherwise the full displayed graph.
        obj=scene.objects.get(self.obj)
        channels=animated(obj) if obj else []
        if self.mode:
            tracks=self.graph_channels(scene,channels)
            scope={(name,fc.data_path,fc.array_index) for name,_,fc in tracks}
            chosen={key for key in linked_keys(scene,self.marked,self.axes) if key[:3] in scope}
            curves=[fc for _,_,fc in tracks]
        else:
            tracks=[]
            chosen=set(self.marked)
            curves=([fc for _,_,fc in self.graph_channels(scene,channels)] if self.picked else
                    channels[self.idx:self.idx+1] if self.idx>=0 else [])
        times={key[3] for key in chosen}
        if len(times)==1:
            # A single key says little without the motion on both sides.
            frame=next(iter(times))
            near=sorted(k[3] for k in self.keys_in_rows(scene,{key[:3] for key in chosen}))
            times.update([max((t for t in near if t<frame),default=frame),min((t for t in near if t>frame),default=frame)])
        if not times:
            for fc in curves:
                keys=fc.keyframe_points
                if keys:times.update((keys[0].co.x,keys[-1].co.x))
        if not times:
            self.report({'INFO'},'请先选择有关键帧的属性')
            return
        start,end=min(times),max(times)
        # Leave space for the ordinate labels even with a narrow graph.
        width=max(1,getattr(self,'R',0)-getattr(self,'L',0))
        margin=min(.24,max(.08,54/width))
        self.length=max(1.,(end-start)/(1-2*margin)) if end>start else 8.
        self.left=(start+end-self.length)/2
        if self.mode and chosen:
            self.fit_marks=self.marked.copy()
            self.fit_scope={key[:3] for key in chosen},start,end
            self.refit(scene,tracks)

    def refit(self,scene,tracks):
        """Scale to the channels and frames of the last fit, whatever their values are now."""
        self.speed_view=self.value_view=None
        chosen,start,end=self.fit_scope
        self.fit_height(scene,[t for t in tracks if any(
            key[:2]==(t[0],t[2].data_path) and (self.mode==2 and vector_property(scene.objects[t[0]],key[1],self.axes) or key[2]==t[2].array_index)
            for key in chosen)],start,end)
        return self.speed_view or self.value_view

    def fitted(self):
        view=self.speed_view if self.mode==2 else self.value_view
        return bool(view) and view[-1]=='fit' and view[1:3]==(self.left,self.length)

    def loosen_height(self):
        """Scale to the result of an edit. A fit to selected keys follows by itself."""
        if not self.fitted():self.speed_view=self.value_view=None

    def fit_height(self,scene,tracks,start,end):
        """Scale to these curves between two frames; higher neighbors may leave the view."""
        fps=scene.render.fps/scene.render.fps_base
        groups={}
        for track in tracks:
            name,ci,fc=track
            merged=self.mode==2 and vector_property(scene.objects[name],fc.data_path,self.axes)
            groups.setdefault((name,fc.data_path,-1 if merged else fc.array_index),[]).append(track)
        values=[]
        width,height=(self.R-self.L)/self.length,300
        for (name,path,_),group in groups.items():
            gain=self.gains.get((name,path),1.)
            if len(group)>1:
                parts=[(ts,vs) for ts,vs,_,_ in speed_intervals(group,start,end,fps,width,height)]
            else:
                fc=group[0][2]
                keys=fc.keyframe_points
                parts=[]
                for j in visible_keys(keys,start,end,segments=True):
                    p,q=keys[j],keys[j+1]
                    if q.co.x<=start or p.co.x>=end or q.co.x<=p.co.x:continue
                    parts.append(graph_samples(fc,p,q,fps,self.mode==2,(q.co.x-p.co.x)*width,height))
                    if self.mode==1 and p.interpolation=='BEZIER':
                        parts.append(((p.co.x,q.co.x),(p.handle_right.y,q.handle_left.y)))
                if self.mode==1:parts.extend(((k.co.x,),(k.co.y,)) for k in keys)
            values.extend(v*gain for ts,vs in parts for t,v in zip(ts,vs) if start-.001<=t<=end+.001)
        if not values:return
        low,high=min(values),max(values)
        if self.mode==2:low=0.
        if high-low<1e-5:
            high+=1
            if self.mode==1:low-=1
        view=(self.graph_scope.copy(),self.left,self.length)
        if self.mode==2:self.speed_view=(*view,high,'fit')
        else:self.value_view=(*view,low,high,'fit')

    @property
    def segments(self):
        if self._segments is None:
            self._segments=[segment for trace in self.graph_cache.traces for segment in trace.paths()]
        return self._segments

    def nearest_segment(self,x,y):
        best=6
        result=None
        paths=self._segments
        if paths is None:paths=(p for trace in self.graph_cache.traces for p in trace.near(x,y))
        for coords,name,ci,j in paths:
            if x<coords[0][0] or x>coords[-1][0]:continue
            for (a,b),(c,d) in zip(coords,coords[1:]):
                # Only spans whose bounding box can beat the current hit.
                if (a>x+best and c>x+best or a<x-best and c<x-best or
                    b>y+best and d>y+best or b<y-best and d<y-best):continue
                dx,dy=c-a,d-b
                u=max(0,min(1,((x-a)*dx+(y-b)*dy)/max(1e-9,dx*dx+dy*dy)))
                distance=math.hypot(x-a-dx*u,y-b-dy*u)
                if distance<=best:
                    best=distance
                    result=name,ci,j
                    self.probe=(a+dx*u,b+dy*u)
        return result

    def speed_link(self,ctx,meta=None):
        if self.mode not in (1,2):return None
        name,ci=(meta[1],meta[2]) if meta else (self.obj,self.idx)
        obj=ctx.scene.objects.get(name)
        tracks=animated(obj) if obj else []
        if not 0<=ci<len(tracks):return None
        fc=tracks[ci]
        keys=fc.keyframe_points
        if meta:j=meta[3]
        else:
            if len(self.marked)!=1:return None
            n,path,axis,frame=next(iter(self.marked))
            if (n,path,axis)!=(name,fc.data_path,fc.array_index):return None
            j=next((i for i,k in enumerate(keys) if k.co.x==frame),-1)
        if not 0<=j<len(keys):return None
        frame=keys[j].co.x
        axis=-1 if self.mode==2 and vector_property(obj,fc.data_path,self.axes) else fc.array_index
        targets=list(join_targets(tracks,fc.data_path,axis,frame))
        if not targets:return None
        enabled=bound(targets) if self.mode==2 else all(continuous(c.keyframe_points[i]) for c,i in targets)
        cmd='continuity:'+json.dumps([name,fc.data_path,axis,frame,not enabled])
        return enabled,cmd

    def uneven_rows(self,scene):
        """Merged properties in the graph whose axes ease differently, limited to selected keys."""
        rows=[]
        for name,path in sorted({k[:2] for k in self.graph_scope}):
            ob=scene.objects.get(name)
            if not ob or ob.pm_lock or not ob.is_editable or not vector_property(ob,path,self.axes):continue
            times=sorted({k[3] for k in self.marked if k[:2]==(name,path)}) if self.marked else None
            if times is not None and len(times)<2:continue
            if even_axes(ob,path,times and set(times),False):rows.append((name,path,times))
        return rows

    def delete_keys(self,ctx,selection):
        if not selection:return
        scene=ctx.scene
        targets=linked_keys(scene,selection,self.axes)
        if 'FINISHED' not in self.edit('multi_delete',value=json.dumps(sorted(targets))):return
        self.marked.clear()
        self.single_on_release=self.hot=None
        self.speed_view=self.value_view=None
        self.dots.clear()
        self._segments=[]
        # Channel indices shift when the last point of an axis goes away.
        # Keep the graph scope and resolve the active channel by identity.
        ob=scene.objects.get(self.obj)
        self.idx=-1
        self.key=0
        if ob and self.prop:
            for ci,fc in enumerate(animated(ob)):
                if fc.data_path!=self.prop or (self.axis>=0 and fc.array_index!=self.axis):continue
                if self.prop=='color' and self.axis<0 and fc.array_index!=3:continue
                self.idx=ci
                self.key=max(0,sum(p.co.x<=scene.frame_current+scene.frame_subframe for p in fc.keyframe_points)-1)
                break
        self.redraw_views()

    def select_segment(self,ctx,segment,operation):
        name,ci,j=segment
        fc=animated(ctx.scene.objects[name])[ci]
        if j<0:
            first,last=self.group_segments[segment]
            ids=first|last
            if not ids:return
            ci,j=next((i,k) for i,c in enumerate(animated(ctx.scene.objects[name]))
                      if c.data_path==fc.data_path for k,point in enumerate(c.keyframe_points)
                      if (name,c.data_path,c.array_index,point.co.x) in (first or last))
        else:ids={(name,fc.data_path,fc.array_index,fc.keyframe_points[i].co.x) for i in (j,j+1)}
        for ident in ids:self.speed_picks.pop(ident,None)
        if operation=='remove':
            self.marked.difference_update(ids)
            self.retarget(ctx)
            return
        if operation=='add':self.marked.update(ids)
        else:self.marked=ids
        self.activate_key(ctx,('key',name,ci,j,False),keep_rows=True)
        self.key=j

    def clear_curves(self):
        self.graph_solo=None
        self.graph_pool=[]
        self.range_anchor=self.key_anchor=None
        self.picked.clear()
        self.marked.clear()
        self.graph_scope.clear()
        self.prop=None
        self.idx=self.axis=-1
        self.speed_view=self.value_view=None
        self.single_on_release=None

    def retarget(self,ctx):
        if not self.marked:
            if not self.mode:self.focus_layers([])
            self.select_objects(ctx,[])
            return
        for name,path,axis,t in sorted(self.marked):
            ob=ctx.scene.objects.get(name)
            if not ob:continue
            for ci,fc in enumerate(animated(ob)):
                if (fc.data_path,fc.array_index)!=(path,axis):continue
                for j,p in enumerate(fc.keyframe_points):
                    if p.co.x==t:
                        self.activate_key(ctx,('key',name,ci,j,False),keep_rows=True)
                        return

    def marker_at(self,scene,x,y):
        if 0<=y<22:
            for left,right,token in self.scene_hits:
                if left<=x<right:return token
        if not self.mode:
            for left,lo,right,hi,name,frame in self.tag_hits:
                if left<=x<right and lo<=y<hi:
                    obj=tag_owner(scene,name)
                    marker=tag_at(obj,frame) if obj else None
                    if marker:return obj.session_uid,frame,marker.as_pointer()

    def select_marker(self,ctx,e,token):
        right=e.type=='RIGHTMOUSE'
        if self.tag_selection is None:self.tag_selection=set()
        if right:
            if token not in self.tag_selection:self.tag_selection={token}
        elif e.shift or e.ctrl or e.oskey:self.tag_selection.symmetric_difference_update({token})
        else:self.tag_selection={token}
        if not self.mode:self.clear_curves()
        self.last_name_click=('',0.,0.,0.)
        self.area.tag_redraw()
        uid,frame,_=token
        name=self.layer_names.get(uid) or next((row[4] for row in self.tag_hits if row[4]==folders.NAME+str(uid)),None)
        if right:
            def draw(menu,context):
                if name:
                    menu.layout.operator('pm.command',text='编辑此标记…').cmd='tag:'+json.dumps(['edit',[name],frame])
                elif len(self.tag_selection)==1:
                    menu.layout.operator('pm.command',text='重命名…').cmd='marker_name'
                label='删除选中标记' if len(self.tag_selection)>1 else '删除此标记'
                menu.layout.operator('pm.command',text=label+'    Del',icon='TRASH').cmd='delete_markers'
            self.open_menu(draw)
        elif e.value=='DOUBLE_CLICK' and not (e.ctrl or e.shift or e.oskey):
            self.command(ctx,'tag:'+json.dumps(['edit',[name],frame]) if name else 'marker_name')
        elif name and not (e.ctrl or e.shift or e.oskey):
            # A drag that starts over a label still reaches the strip or trim grip.
            strip=self.pick_at(*self.mouse)
            if name.startswith(folders.NAME):
                if strip and strip[0] in ('folder_strip','folder_left','folder_right'):self.drag=('tag_press',strip),*self.mouse
            elif strip and strip[0] in ('move','left','right') and not ctx.scene.objects[name].pm_lock:
                self.drag=('tag_press',strip),*self.mouse

    def scene_marker(self,scene):
        """The scene marker that is picked, when it is the only one."""
        if not self.tag_selection or len(self.tag_selection)!=1:return
        uid,frame,pointer=next(iter(self.tag_selection))
        return None if uid else next((m for m in scene.timeline_markers if m.frame==frame and m.as_pointer()==pointer),None)

    def add_marker(self,ctx):
        """Drop a marker on the playhead at once, then ask for its name. While playing it only drops it."""
        s=ctx.scene
        t=s.frame_current
        find=lambda:next((m for m in s.timeline_markers if m.frame==t),None)
        if not find():self.edit('marker',value=language.native('标记')+' '+str(t))
        marker=find()
        self.redraw_views()
        if not marker or ctx.screen.is_animation_playing:return
        self.tag_selection={(0,marker.frame,marker.as_pointer())}
        self.name_marker(ctx)

    def name_marker(self,ctx):
        """The name opens right above its marker, clear of the marker and of the place that was clicked."""
        s=ctx.scene
        marker=self.scene_marker(s)
        if not marker:return
        if s.tool_settings.lock_markers:
            self.say('标记已锁定')
            return
        x=self.L+(marker.frame-self.left)/self.length*(self.R-self.L)
        row=22+(26 if self.show_wave and not self.mode and self.H>125 and timeline_media.strips(s) else 0)
        self.naming=True
        self.open_at(max(self.L,min(self.R,x))+90,row+20,lambda:bpy.ops.wm.call_panel('INVOKE_DEFAULT',name='PM_PT_marker_name',keep_open=False))

    def open_at(self,x,y,show):
        """Blender opens its popups at the pointer. Open one somewhere else in the timeline and put the pointer back."""
        back=self.mouse_at
        unit=self.unit
        self.win.cursor_warp(round(self.reg.x+getattr(self,'pad',0)+x*unit),round(self.reg.y+y*unit))
        try:show()
        finally:
            if back:self.win.cursor_warp(*back)

    def delete_markers(self,ctx):
        if not self.tag_selection or ctx.screen.is_animation_playing:return
        if 'FINISHED' in self.edit('delete_markers',value=json.dumps(sorted(self.tag_selection))):
            # Retain keyboard focus until another selection; a second Delete
            # must never fall through to the underlying layer.
            self.tag_selection.clear()
            self.redraw_views()

    def layer_menu(self,ctx,name,x,y):
        if name not in self.layers:self.apply_layer_selection(ctx,[name])
        elif self.obj!=name:self.apply_layer_selection(ctx,[n for n in self.layers if n!=name]+[name])
        # Opened on a layer's row, so it is about layers even inside a selected folder.
        self.folder_picks=set()
        objects=[ctx.scene.objects[n] for n in self.targets(ctx,name)]
        ob=ctx.scene.objects[name]
        editable=[o for o in objects if o.is_editable and not o.pm_lock]
        names=[o.name for o in editable]
        paths={p for o in objects for k,p,*_ in layer_props(o,animated(o),self.full_lights) if k<4}
        frame=ctx.scene.frame_current
        existing=[n for n in names if tag_at(ctx.scene.objects[n],frame)]
        tagged=set(existing)
        missing=[n for n in names if n not in tagged]
        def draw(menu,context):
            root=menu.layout
            def item(row,label,cmd):
                row.operator('pm.command',text=label).cmd=cmd
            if ob.type=='MESH':
                matte.options(root.submenu('遮罩'),self,ctx,ob)
            switches=root.submenu('开关')
            if all(o.is_editable for o in objects):
                item(switches,'显示' if all(o.hide_get() for o in objects) else '隐藏','layer:hide')
                item(switches,'解锁' if all(o.pm_lock for o in objects) else '锁定','layer:lock')
                item(switches,'取消害羞' if ob.pm_shy else '害羞图层','layer:shy')
            item(switches,'显示害羞图层' if self.hide_shy else '隐藏害羞图层','shy_all')
            item(switches,'独显所选图层','layer:solo')
            if editable:
                arrange=root.submenu('排列')
                for title,cmd in [('置顶','top'),('上移一层','up'),('下移一层','down'),('置底','bottom')]:
                    item(arrange,title,'layer:'+cmd)
            if self.solo:item(switches,'清除独显','solo_clear')
            transform=root.submenu('变换')
            item(transform,'收起变换' if self.transforms_open(self.targets(ctx,name)) else '展开变换','layer:expand')
            for key,title in (('P','位置'),('S','缩放'),('R','旋转'),('T','不透明度')):
                if key=='R' and not any(p.startswith('rotation_') for p in paths):continue
                if key!='R' and PROP[key] not in paths:continue
                item(transform,title+'     '+key,'layer:prop'+key)
            if editable:
                transform.separator()
                item(transform,'三维锚点    Y','anchor_view')
            if name in names:
                fx.motion_menu(root,ob,self.full_lights)
            timing=root.submenu('时间')
            item(timing,'转到入点    I','layer:I')
            item(timing,'转到出点    O','layer:O')
            if name in names:
                timing.separator()
                item(timing,'入点移至播放头    [','layer:start')
                item(timing,'出点移至播放头    ]','layer:end')
                item(timing,'修剪入点    Alt [','layer:trim_start')
                item(timing,'修剪出点    Alt ]','layer:trim_end')
                if any(o.pm_span for o in editable):
                    item(timing,'取消修剪','layer:reset_span')
                    def _span_broken(o):
                        if not o.pm_span or OWN in o:return False
                        try:check_span(o,ctx.scene);return False
                        except ValueError:return True
                    if any(_span_broken(o) for o in editable):
                        item(timing,'强制清除出入点','layer:force_reset_span')
                timing.separator()
                item(timing,'分割图层    Ctrl Shift D','split_layer')
            if names:
                tags=root.submenu('标签')
                def tag(label,action,targets,t):
                    item(tags,label,'tag:'+json.dumps([action,targets,t]))
                if missing:tag('添加标记…','add',missing,frame)
                if existing:
                    tag('编辑当前帧标记…','edit',existing,frame)
                    tag('删除当前帧标记','remove',existing,frame)
                item(root,'图层颜色…','layer:color')
            root.separator()
            reveal=root.submenu('显示')
            item(reveal,'关键帧属性    U','show')
            item(reveal,'全部时间    Home','fit')
            item(reveal,'图层工作区    Ctrl Alt B','range')
            item(reveal,'重置工作区范围','reset_work')
            if editable:
                item(root,'添加效果…','effects')
                item(root,'对齐…    D','window:align')
                item(root,'错帧…','window:stagger')
                create=root.submenu('创建')
                item(create,'控制空对象','controller')
                if len(names)>1:item(create,'每层各绑一个空对象','controller:each')
                if name in names:
                    fx.effect_item(create,ob,'SLIDER','滑块控制器','PREFERENCES')
                    sliders=list(slider_names(ob))
                    if sliders:
                        remove=create.submenu('移除滑块控制器')
                        for key in sliders:item(remove,key,'remove_slider:'+json.dumps([name,key]))
                item(create,'居中锚点','pivot:XZ:4')
            if comps.source(ob):
                item(root,'打开预合成','comp:open')
                item(root,'还原为分组','folder:restore')
                item(root,'解除预合成','comp:unpack')
            if editable:
                item(root,'编入新分组    Ctrl G','folder:new')
                if any(self.containers.get(n) for n in names):item(root,'移出分组    Ctrl Shift G','folder:out')
            if len(editable)==len(objects):item(root,'预合成…','comp:pack')
            root.separator()
            item(root,'剪切图层    Ctrl X','layers_cut')
            item(root,'复制图层    Ctrl C','layers_copy')
            if workflow.layer_clip:item(root,'粘贴图层    Ctrl V','layers_paste')
            item(root,'原位复制图层    Ctrl D','duplicate')
            item(root,'反选','layer:invert')
            if any(o.children for o in objects):item(root,'选择子级','layer:children')
            if ob.type=='CURVE' and len(names)>1:item(root,'沿路径运动…','layer:follow')
            if any(getattr(con,'target',None) and con.target.get('_pm_rail') for o in editable for con in o.constraints):
                item(root,'解除沿路径运动','layer:detach')
            if name in names:item(root,'重命名…','layer:rename')
            if editable:item(root,'删除图层','layer:delete')
        self.set_divider_cursor(False)
        self.open_menu(draw)

    def transforms_open(self,names):
        return all(n in self.opened and n not in self.transform_closed and n not in self.filt for n in names)

    def layer_command(self,ctx,cmd):
        scene=ctx.scene
        obj=scene.objects.get(self.obj)
        if not obj:return
        names=self.targets(ctx,self.obj)
        if cmd=='follow':bpy.ops.pm.follow('INVOKE_DEFAULT',path=obj.name)
        elif cmd=='detach':timeline_media.detach(ctx,names)
        elif cmd=='shy':self.mark_shy(ctx,self.obj)
        elif cmd in ('top','up','down','bottom'):self.arrange(ctx,cmd)
        elif cmd=='delete':self.delete_layers(ctx)
        elif cmd in ('hide','lock'):
            self.layer_edit('layers_'+cmd,self.obj,value=json.dumps(names))
            self.native_selection=self.selection_state(ctx)
        elif cmd=='solo':
            self.apply_solo(ctx,{scene.objects[n].session_uid for n in names})
        elif cmd=='expand':
            if self.transforms_open(names):self.transform_closed.update(names)
            else:
                self.opened.update(names)
                self.transform_closed.difference_update(names)
                for n in names:self.filt.pop(n,None)
        elif cmd=='reset_span':
            self.layer_edit('reset_span',self.obj,value=json.dumps(self.targets(ctx,self.obj,True)))
        elif cmd=='force_reset_span':
            self.layer_edit('force_reset_span',self.obj,value=json.dumps(self.targets(ctx,self.obj,True)))
        elif cmd.startswith('prop'):
            self.shortcut_properties(ctx,SimpleNamespace(type=cmd[-1],shift=False,alt=False))
        elif cmd in ('I','O','start','end','trim_start','trim_end'):
            self.layer_timing(scene,obj,cmd in ('I','start','trim_start'),cmd in ('I','O'),cmd.startswith('trim_'))
        elif cmd=='color':
            self.label_targets=names
            self.popup=('label',self.obj,*self.mouse)
            self.pop_hits=[]
            self.pop_scroll=0
        elif cmd=='rename':
            self.begin_name(obj)
        elif cmd in ('invert','children'):
            selected=set(names)
            if cmd=='children':
                selected={child.name for n in names for child in scene.objects[n].children_recursive}
            self.apply_layer_selection(ctx,[n for n in self.filtered_layers if (n in selected)==(cmd=='children')])

    def layer_timing(self,scene,obj,start,jump,trim):
        if jump:self.pause_playback()
        folder=folders.active(self,bpy.context)
        if folder:
            try:folders.timing(self,bpy.context,folder,start,jump,trim)
            except ValueError as exc:self.say(str(exc))
            return
        edge=span(obj,scene)[0 if start else 1]
        if jump:
            scene.frame_set(edge)
            if not self.left<=edge<=self.left+self.length:self.left=edge-.5*self.length
        else:
            self.edit(('left' if start else 'right') if trim else 'move',
                      delta=scene.frame_current-edge,grouped=trim,
                      value=json.dumps(self.strip_group(scene,obj.name)))

    def box_rows(self,y,keys):
        args,_,origin=self.drag
        low,high=sorted((origin,y))
        rows=[row for lo,hi,row in self.property_bands if lo<high and hi>low]
        if args[1]=='add':return list(dict.fromkeys(self.picked+rows))
        if args[1]=='remove':
            keep={k[:3] for k in keys}|{(n,p,-1) for n,p,_,_ in keys}
            return [row for row in self.picked if row not in rows or row in keep]
        return rows

    def box_layers(self,ctx,x,y):
        # Crossing an expanded property row turns even a bottom-up sweep
        # into a key selection. Empty space on that row must not select bars.
        args,x0,y0=self.drag
        lo,hi=sorted((x0,x))
        bottom,top=sorted((y0,y))
        self.box_folders=()
        def groups(op):
            # A folder's row stands for the layers inside it.
            uids=[a[1] for i,j,w,h,a in self.hit if a[0]==op and i<=hi and i+w>=lo and j<top and j+h>bottom]
            if not uids:return []
            nodes=[n for n in folders.current(self,ctx).walk() if n.uid in uids and not n.ob]
            self.box_folders=tuple(n.uid for n in nodes)
            return [n for f in nodes for n in folders.movable(self,ctx,f)]
        if args[0]=='blank':
            hits=list(dict.fromkeys(a[1] for i,j,w,h,a in self.hit if a[0]=='select' and a[2]==-1
                      and j<top and j+h>bottom and not ctx.scene.objects[a[1]].pm_lock))
            hits=list(dict.fromkeys(hits+groups('folder')))
        else:
            if self.mode or not args[2]:return None
            if any(l<top and h>bottom for l,h,_ in self.property_bands):return None
            hits=[a[1] for i,j,w,h,a in self.hit if a[0]=='move'
                  and i<=hi and i+w>=lo and j<=top and j+h>=bottom
                  and not ctx.scene.objects[a[1]].pm_lock]
            hits=list(dict.fromkeys(hits+groups('folder_strip')))
            if not hits:return None
        if y>y0:hits.reverse()
        if args[1]=='replace':return hits
        included=set(hits)
        keep=[n for n in self.layers if n not in included]
        return keep+hits if args[1]=='add' else keep

    def speed_side(self,meta,y):
        rows=self.speed_rows.get(meta)
        if rows and abs(rows[0]-rows[1])>1:
            return abs(y-rows[1])<abs(y-rows[0])

    def shifted_picks(self,dt,gesture=None):
        if isinstance(gesture,motion.Stretch):
            pivot=gesture.pivot
            scale=1+dt/(gesture.origin-pivot)
            return {(n,p,a,motion.f32(pivot+(t-pivot)*scale)):out for (n,p,a,t),out in self.speed_picks.items()}
        return {(n,p,a,motion.f32(t+dt)):out for (n,p,a,t),out in self.speed_picks.items()}

    def box_keys(self,x,y):
        args,x0,y0=self.drag
        inside=set()
        last=None
        picks=self.speed_picks.copy() if args[1]=='add' else {}
        for cx,cy,ids,meta in self.dots:
            if min(x,x0)<=cx<=max(x,x0) and min(y,y0)<=cy<=max(y,y0):
                if self.mode==2:
                    side=self.speed_side(meta,cy)
                    for ident in ids:
                        if ident in inside or side is None:picks.pop(ident,None)
                        else:picks[ident]=side
                inside.update(ids)
                last=meta
        # In a graph, missing every key is a no-op, just like a blank click.
        # Share this result between the drag preview and the final selection.
        self.box_speeds=self.speed_picks if not inside or args[1]=='remove' else picks
        if self.mode and not inside:return self.marked,None
        if args[1]=='add':return self.marked|inside,last
        if args[1]=='remove':return self.marked-inside,None
        return inside,last

    def activate_key(self,ctx,meta,*,keep_rows=False):
        self.layers.clear()
        _,name,ci,k,grouped=meta
        fc=animated(ctx.scene.objects[name])[ci]
        self.obj,self.idx,self.key=name,ci,k
        self.prop=fc.data_path
        self.axis=-1 if grouped or vector_property(ctx.scene.objects[name],self.prop,self.axes) else fc.array_index
        # Remember an explicit key pick as a row selection too, so switching
        # views or Shift-clicking a second row cannot revive unrelated axes.
        tokens=set()
        for n,path,a in {key[:3] for key in self.marked}:
            ob=ctx.scene.objects.get(n)
            if ob:
                merged=path=='color' or vector_property(ob,path,self.axes)
                tokens.add((n,path,-1 if merged else a))
        current=(name,self.prop,-1 if self.prop=='color' else self.axis)
        # Box selection changes the editable points, never the set of
        # displayed curves. Only changing the property rows isolates an axis.
        if not (self.mode and keep_rows and self.picked):
            self.picked=sorted(tokens-{current})+[current]
        self.sync_key_objects(ctx,self.marked,name)
        # When a pair is selected, edit the interval between the two keys.
        if k and (name,fc.data_path,fc.array_index,fc.keyframe_points[k-1].co.x) in self.marked:
            self.key=k-1

    def toggle_animated(self,ctx):
        # An active object can remain after deselection. Use the selection,
        # never the last active name, to decide whether U applies globally.
        objects=ctx.view_layer.objects
        selected={n for n,_,_ in self.picked} | {k[0] for k in self.marked}
        if not selected:
            selected=set(self.layers) | {ob.name for ob in ctx.selected_objects}
        targets={n:objects.get(n) for n in selected} if selected else {ob.name:ob for ob in objects}
        keyed={n for n,ob in targets.items() if ob and has_animated_rows(ob,self.full_lights)}
        # A mixed selection always opens together on the first press.
        close=all(n in self.opened and self.filt.get(n)=='U' for n in keyed)
        self.opened.difference_update(targets)
        for n in targets:self.filt.pop(n,None)
        self.pinned.difference_update(targets)
        if not close:
            self.pinned.update(keyed)
            self.sections_closed={k for k in self.sections_closed if not (k[0] in keyed and k[2])}
            self.opened.update(keyed)
            self.filt.update(dict.fromkeys(keyed,'U'))
        elif not self.mode:
            self.marked={k for k in self.marked if k[0] not in targets}
        if close and self.mode:self.clear_curves()
        if not selected:self.scroll=0
        self.reveal=bool(selected and self.obj in selected and not any(n==self.obj for _,_,n in self.layer_rows))

    def shortcut_properties(self,ctx,e):
        # Filtering is per layer; Shift adds/removes one row without changing
        # any animation. Alt+Shift keeps the existing key-insertion shortcut.
        scene=ctx.scene
        active=self.obj or (ctx.active_object.name if ctx.active_object and ctx.active_object.select_get() else '')
        names=self.layers or [active]
        targets=[]
        for name in names:
            obj=ctx.view_layer.objects.get(name)
            if not obj:continue
            path=transforms(obj)[1][0] if e.type=='R' else PROP[e.type]
            channels=animated(obj)
            available={p for k,p,*_ in layer_props(obj,channels,self.full_lights)
                       if k<4 or name in self.extra}
            if path not in available:continue
            split=(name,path) in self.axes
            axis=self.axis if split and self.obj==name and self.prop==path else -1
            if e.alt and e.shift:
                if split and axis<0:axis=0
                targets.append((name,path,axis))
                self.opened.add(name)
                self.filt[name]={path}
                continue
            old=self.filt.get(name)
            if name not in self.opened or (not old and name in self.transform_closed):shown=set()
            elif old=='U':shown={c.data_path for c in channels}
            elif isinstance(old,frozenset):shown={p for p,i in old if p in available}
            elif isinstance(old,set):shown=old.copy()
            elif old:shown={old}
            else:shown=available
            if e.shift:shown=shown^{path}
            else:shown=set() if shown=={path} else {path}
            if shown:
                self.opened.add(name)
                self.filt[name]=shown
                if path=='location' and spatial.MODE in obj and path in shown:
                    targets.append((name,spatial.PATH,0))
                elif path in shown and (not split or axis>=0):targets.append((name,path,axis))
            else:
                self.opened.discard(name)
                self.filt.pop(name,None)
        self.pinned.update(n for n in names if n in self.opened)
        self.obj=active
        self.marked.clear()
        self.graph_scope.clear()
        self.picked.clear()
        self.prop=None
        self.axis=self.idx=-1
        if targets:
            if e.alt and e.shift:
                if len(targets)==1:
                    self.obj,path,axis=targets[0]
                    self.edit('insert',value=path,delta=axis)
                else:self.edit('insert_sweep',value=json.dumps(targets))
            self.obj,path,axis=targets[-1]
            self.focus(ctx,path,axis)
            self.picked=targets
        self.reveal=not any(n==self.obj for _,_,n in self.layer_rows)
        self.redraw_views()

    def clipboard_part(self,ctx,op):
        global clip
        action,kind=op.split('_')
        try:
            if action=='copy':
                if kind=='curve':clip=None
                motion.capture(ctx.scene,self.marked,self.axes,kind)
                if kind=='curve':
                    # Keep the older batch-ease command in sync for single spans.
                    row=motion.choose_part(motion.parts[kind],-1,kind)
                    seg=row[1] if len(row)==2 else None
                    clip=(seg[0][0],*seg[1],*seg[2]) if seg and seg[0][0] in ('LINEAR','BEZIER') else None
                return
            if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
            motion.paste_part(ctx.scene,self.marked,self.axes,kind)
            path_keys.seat_all(ctx.scene)
            self.speed_view=self.value_view=None
            self.sync_handle()
            bpy.ops.ed.undo_push(message='PotatoKey · 只粘贴'+('缓动曲线' if kind=='curve' else '数值'))
        except CHANNEL_ERRORS as exc:
            self.report({'WARNING'},str(exc))

    def clipboard_keys(self,ctx,op):
        global key_clipboard
        try:
            if op=='keys_copy':
                key_clipboard=()
                if self.marked:
                    selected=linked_keys(ctx.scene,self.marked,self.axes)
                    key_clipboard=copy_keyframes(ctx.scene,selected)
                elif self.picked:
                    key_clipboard=copy_keyframes(ctx.scene,self.keys_in_rows(ctx.scene,self.picked))
                else:
                    key_clipboard=copy_layers(ctx.scene,self.layers)
                workflow.clip_kind='keys'
                workflow.mark_copy()
                return
            if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
            names=set(self.layers) or {n for n,_,_ in self.picked} or {k[0] for k in self.marked}
            rows,foreign=motion.paste_targets(ctx,key_clipboard,names)
            left=0
            if op=='keys_offset':pasted=motion.offset_paste(ctx.scene,rows,'')
            else:pasted,left=motion.direct_paste(ctx.scene,rows,foreign)
            path_keys.seat_all(ctx.scene)
            # Reveal hidden destinations without changing already visible rows.
            rows=set(self.property_order)
            hidden={n for n,p,a,_ in pasted if (n,p,a) not in rows and (n,p,-1) not in rows}
            if hidden:
                self.opened.update(hidden)
                self.filt.update(dict.fromkeys(hidden,'U'))
                self.sections_closed={k for k in self.sections_closed if not (k[0] in hidden and k[2])}
            self.marked=pasted
            self.key_anchor=min(pasted,key=lambda k:k[3])
            self.single_on_release=self.hot=None
            self.picked.clear()
            self.retarget(ctx)
            if self.mode:self.graph_scope={k[:3] for k in pasted}
            self.speed_view=self.value_view=None
            self.sync_handle()
            bpy.ops.ed.undo_push(message='PotatoKey · 粘贴关键帧')
            if left:self.say(f'{left} 条属性目标图层用不上，已跳过')
        except CHANNEL_ERRORS as exc:
            self.report({'WARNING'},str(exc))
            self.say(language.native(str(exc)))

    def nudge_keys(self,ctx,delta):
        if not self.marked:return
        selected=linked_keys(ctx.scene,self.marked,self.axes)
        result=self.edit('multi_shift',value=json.dumps(sorted(selected)),delta=delta)
        if 'FINISHED' not in result:return
        if self.speed_picks:self.speed_picks=self.shifted_picks(delta)
        self.marked={(n,p,a,struct.unpack('f',struct.pack('f',t+delta))[0]) for n,p,a,t in self.marked}
        self.retarget(ctx)
        first=min(k[3] for k in self.marked)
        last=max(k[3] for k in self.marked)
        if last-first<self.length*.94:
            pad=.03*self.length
            self.left=min(first-pad,max(self.left,last+pad-self.length))
        self.redraw_views()

    def pause_playback(self):
        # Stop the playback timer before seeking. Keep the displayed frame, including in reverse.
        if self.win.screen.is_animation_playing:
            bpy.ops.screen.animation_cancel(restore_frame=False)

    def seek(self,ctx,fr,snap):
        scene=ctx.scene
        pixels=(self.R-self.L)/self.length
        target=math.floor(fr+1/(pixels*self.unit)) if not self.mode and pixels>=4 else round(fr)
        self.snap_target=None
        if snap:
            times={k[3] for _,_,ids,_ in self.dots for k in ids}
            times.update(m.frame for m in scene.timeline_markers)
            nearest=min(times,key=lambda t:abs(fr-t),default=None)
            if nearest is not None and abs(nearest-fr)*(self.R-self.L)<=10*self.length:
                target=self.snap_target=nearest
        moved=scene.frame_current+scene.frame_subframe!=target
        if moved:scene.frame_set(math.floor(target),subframe=target-math.floor(target))
        if self.seek_drag:self.seek_drag.frame=scene.frame_current,scene.frame_subframe
        return moved

    def range_selection(self,order,current,target,extend,toggle):
        anchor=self.range_anchor
        if anchor not in current or anchor not in order:
            anchor=next((row for row in reversed(current) if row in order),None)
        if extend and anchor is not None and target in order:
            start,end=order.index(anchor),order.index(target)
            step=1 if end>=start else -1
            rows=[order[i] for i in range(start,end+step,step)]
            if toggle:
                included=set(rows)
                rows=[row for row in current if row not in included]+rows
            return rows,anchor
        if toggle:
            rows=list(current)
            if target in rows:rows.remove(target)
            else:rows.append(target)
            return rows,rows[-1] if rows else None
        return [target],target

    def keys_in_rows(self,scene,rows,lo=-math.inf,hi=math.inf):
        # Resolve once per object. A merged property includes only the real
        # component keys at each time, with no insertion or resampling.
        requested={}
        for n,p,a in rows:requested.setdefault(n,set()).add((p,a))
        result=set()
        for n,channels in requested.items():
            ob=scene.objects.get(n)
            if not ob:continue
            for fc in animated(ob):
                p,a=fc.data_path,fc.array_index
                if (p,a) not in channels and ((p,-1) not in channels or p=='color' and a!=3):continue
                result.update((n,p,a,k.co.x) for k in fc.keyframe_points if lo<=k.co.x<=hi)
        return result

    def timeline_range(self,scene,ids):
        if self.mode or not self.key_anchor or self.key_anchor not in self.marked:return None
        def row(key):
            n,p,a,_=key
            return (n,p,a) if (n,p,a) in self.property_order else (n,p,-1)
        end=next(iter(ids))
        first,last=row(self.key_anchor),row(end)
        if first==last or first not in self.property_order or last not in self.property_order:return None
        i,j=sorted((self.property_order.index(first),self.property_order.index(last)))
        lo,hi=sorted((self.key_anchor[3],end[3]))
        return self.keys_in_rows(scene,self.property_order[i:j+1],lo,hi)

    def choose_property(self,ctx,name,path,axis,extend,select_keys=False,toggle=False):
        self.layers.clear()
        items,anchor=self.range_selection(self.property_order,self.picked,(name,path,axis),extend,toggle)
        if items:
            self.obj,path,axis=items[-1]
            self.focus(ctx,path,axis)
            self.picked=items
            self.range_anchor=anchor
            if (select_keys or extend or toggle) and not self.mode:
                self.marked=self.keys_in_rows(ctx.scene,items)
            self.sync_key_objects(ctx,items,self.obj)
        else:
            self.clear_curves()
            self.select_objects(ctx,[])
        self.area.tag_redraw()

    def choose_layer(self,ctx,name,extend,toggle=False):
        if extend and self.anchor_rows:
            folders.extend(self,ctx,[name],toggle)
            return
        layers=[n for n in self.layers if ctx.view_layer.objects.get(n)]
        if not layers and self.obj and not self.prop and ctx.view_layer.objects.get(self.obj):
            layers=[self.obj]
        layers,anchor=self.range_selection(list(self.filtered_layers),layers,name,extend,toggle)
        self.apply_layer_selection(ctx,layers)
        self.range_anchor=anchor

    def selection_state(self,ctx):
        # Blender may keep an active object after deselecting every object.
        # Ignore that pointer unless it belongs to the current selection.
        ids=frozenset(ob.session_uid for ob in ctx.selected_objects)
        active=ctx.view_layer.objects.active
        uid=active.session_uid if active and active.session_uid in ids else None
        return ctx.scene.session_uid,ctx.view_layer.name,ids,uid

    def sync_selection(self,ctx,state=None):
        # Native selection notifiers and viewport input trigger a redraw.
        # Never write back from paint, nor replace a property/key selection
        # just because Blender repainted the same selected objects.
        if ctx.mode!='OBJECT' or self.drag or self.number_edit or self.popup:return False
        if state is None:state=self.selection_state(ctx)
        _,_,ids,active=state
        clicked=self.viewport_click
        undone=self.undone and not clicked
        self.viewport_click=self.undone=False
        if state==self.native_selection:
            if not clicked:return False
            focus=self.layer_names.get(active,'')
            if (focus and self.obj==focus) or (not ids and not self.obj and not self.layers):return False
        previous=self.native_selection
        self.native_selection=state
        self.picked_here=False
        # Undo also rolls the native selection back. Keep the curves being edited
        # on screen unless it really moved to another layer.
        if undone and self.mode and self.picked:
            shown={ctx.view_layer.objects.get(k[0]) for k in self.picked}
            if None not in shown and (not ids or {o.session_uid for o in shown}<=ids):return False
        # Animated layer trims can drop the native selection automatically.
        # Do not discard an ongoing curve/key edit when passing the out-point.
        if previous and not clicked and previous[:2]==state[:2] and ids<previous[2] and (self.layers or self.picked or self.marked):
            removed=[ctx.view_layer.objects.get(self.layer_names.get(uid,'')) for uid in previous[2]-ids]
            # A layer that blinks may be back by now, but Blender dropped it with the others.
            held=[ctx.view_layer.objects.get(n) for n in self.layers]
            if all(ob and blinks(ob) for ob in removed) and any(ob and ob.hide_viewport for ob in removed+held):return False
        layers=[name for uid,name in self.layer_names.items() if uid in ids and uid!=active]
        if active in self.layer_names:layers.append(self.layer_names[active])
        if self.hide_shy:layers=[n for n in layers if not ctx.view_layer.objects[n].pm_shy]
        self.focus_layers(layers)
        self.speed_view=self.value_view=None
        self.single_on_release=None
        self.last_name_click=('',0.,0.,0.)
        self.hot=None
        return bool(layers)

    def focus_layers(self,layers):
        self.tag_selection=None
        self.anchor_rows=()
        self.graph_pool=[]
        self.range_anchor=layers[-1] if layers else None
        self.key_anchor=None
        self.layers=layers
        self.obj=layers[-1] if layers else ''
        self.picked.clear()
        self.graph_scope.clear()
        self.marked.clear()
        self.prop=None
        self.axis=-1
        self.idx=0 if layers else -1
        self.key=0

    def apply_layer_selection(self,ctx,layers):
        self.focus_layers(layers)
        self.select_objects(ctx,layers)
        self.area.tag_redraw()

    def select_objects(self,ctx,names,*,restore=False):
        # Do not focus_layers here: a native selection notification must not
        # replace a key selection or change which curves are displayed.
        if ctx.mode!='OBJECT':return
        objects=ctx.view_layer.objects
        wanted={}
        for name in names:
            ob=objects.get(name)
            if ob and (restore or (not ob.hide_select and ob.visible_get())):
                wanted[name]=ob
        selected={o.name:o for o in ctx.selected_objects}
        current=next(reversed(wanted.values()),None)
        if selected.keys()!=wanted.keys() or objects.active!=current:
            for name,ob in selected.items():
                if name not in wanted:ob.select_set(False)
            for name,ob in wanted.items():
                if name not in selected:ob.select_set(True)
            objects.active=current
            self.redraw_views()
        self.native_selection=self.selection_state(ctx)
        self.picked_here=True

    def choice_before_undo(self,ctx):
        """What Blender is about to roll back together with the edit, or None to let it."""
        if ctx.mode!='OBJECT' or not (self.obj or self.layers or self.picked or self.marked):return None
        state=self.selection_state(ctx)
        # An undo in the viewport may take back a click made there.
        if not (self.undone or self.picked or self.prop or self.marked or (self.picked_here and state==self.native_selection)):return None
        active=ctx.view_layer.objects.active
        ob=ctx.view_layer.objects.get(self.obj)
        channels=animated(ob) if ob else ()
        fc=channels[self.idx] if 0<=self.idx<len(channels) else None
        return (state,active.session_uid if active else None,state==self.native_selection,
                (fc.data_path,fc.array_index) if fc else None)

    def choice_after_undo(self,ctx,choice):
        (scene,layer,ids,_),active,synced,channel=choice
        if ctx.mode!='OBJECT' or (ctx.scene.session_uid,ctx.view_layer.name)!=(scene,layer):return
        objects=ctx.view_layer.objects
        self.track_names(objects)
        here={o.session_uid:o for o in objects}
        names={o.name for o in here.values()}
        # Layers this undo took away go; with none left, follow Blender.
        chosen={n for n in (*self.layers,self.obj,*(k[0] for k in (*self.picked,*self.marked))) if n}
        if not chosen&names:return
        if chosen-names:
            self.layers=[n for n in self.layers if n in names]
            self.picked=[k for k in self.picked if k[0] in names]
            self.marked={k for k in self.marked if k[0] in names}
            self.graph_scope={k for k in self.graph_scope if k[0] in names}
            self.anchor_rows=()
            if self.obj not in names:
                self.range_anchor=self.key_anchor=channel=None
                self.obj,self.prop,self.axis=self.picked[-1] if self.picked else (self.layers[-1] if self.layers else next(iter(chosen&names)),None,-1)
                if self.prop:channel=self.prop,max(0,self.axis)
        for uid,ob in here.items():
            if ob.select_get()!=(uid in ids):ob.select_set(uid in ids)
        objects.active=here.get(active) or objects.get(self.obj)
        # Curves are numbered by position, and an undo may add or remove some.
        rows=[(fc.data_path,fc.array_index) for fc in animated(objects[self.obj])] if self.obj in names else []
        same=[i for i,row in enumerate(rows) if row[0]==self.prop and self.axis in (-1,row[1])]
        self.idx=rows.index(channel) if channel in rows else same[0] if same else -1 if self.prop or not self.obj else 0
        if synced:self.native_selection=self.selection_state(ctx)
        self.redraw_views()

    def sync_key_objects(self,ctx,keys,active=None):
        names={key[0] for key in keys}
        self.select_objects(ctx,sorted(names,key=lambda n:(n==active,n)))

    def preview_box_objects(self,ctx,layers,keys,last):
        if ctx.mode!='OBJECT':return
        if self.box_original is None:
            active=ctx.view_layer.objects.active
            self.box_original=([ob.name for ob in ctx.selected_objects],active.name if active else '')
        if layers is not None:self.select_objects(ctx,layers)
        elif self.mode and keys==self.marked and not last:self.restore_box_objects(ctx)
        else:self.sync_key_objects(ctx,keys,last[1] if last else self.obj)

    def restore_box_objects(self,ctx):
        if self.box_original is None:return
        names,active=self.box_original
        self.box_original=None
        if ctx.mode!='OBJECT':return
        self.select_objects(ctx,names,restore=True)
        ctx.view_layer.objects.active=ctx.view_layer.objects.get(active)
        self.native_selection=self.selection_state(ctx)
        self.redraw_views()

    def dimension_command(self,ctx,cmd):
        op,name,path,axis=json.loads(cmd)
        ob=ctx.scene.objects.get(name)
        if not ob or path not in {p for p,_,_ in props(ob)}:return
        if op=='split' and not can_split(path):return
        self.obj=name
        self.layers.clear()
        if op=='split':
            if (path=='location' and spatial.MODE in ob) or vector_gaps(ob,path)[0]:
                if 'FINISHED' not in self.edit('split_vector',value=path):return
            self.axes.add((name,path))
            # Splitting reveals the rows. No individual axis was picked yet.
            self.clear_curves()
            self.area.tag_redraw()
            return
        elif op=='join':self.axes.discard((name,path))
        axis=max(0,axis) if (name,path) in self.axes else -1
        if op=='add':self.edit('insert',value=path,delta=axis)
        self.speed_view=None
        self.focus(ctx,path,axis)
        self.area.tag_redraw()
        self.accent()

    def focus(self,ctx,path,axis=-1):
        self.graph_pool=[]
        self.range_anchor=(self.obj,path,axis)
        self.key_anchor=None
        self.speed_view=self.value_view=None
        self.picked=[(self.obj,path,axis)]
        self.prop=path
        self.axis=axis
        self.graph_scope.clear()
        self.marked.clear()
        self.key=0
        obj=ctx.scene.objects.get(self.obj)
        if not obj:return
        items=[(i,c) for i,c in enumerate(animated(obj)) if c.data_path==path and
               (c.array_index==axis or (axis<0 and (path!='color' or c.array_index==3)))]
        if self.mode==1 and (self.obj,path) in self.value_axes and axis<0:
            items.sort(key=lambda pair:pair[1].array_index!=self.value_axes[self.obj,path])
        self.idx=items[0][0] if items else -1
        if items:
            self.key=max([k for k,p in enumerate(items[0][1].keyframe_points) if p.co.x<=ctx.scene.frame_current] or [0])

    def value_targets(self,ctx,name,path):
        if path=='color':return [name]
        return [n for n in self.targets(ctx,name,True) if path in {p for p,*_ in props(ctx.scene.objects[n])}] or [name]

    def grouped_property(self,scene):
        ob=scene.objects.get(self.obj)
        return bool(ob and (self.obj,self.prop) not in self.axes and
                    any(p==self.prop and len(letters)>1 for p,_,letters in props(ob)))

    def edit(self,op,**kw):
        if (self.idx<0 or (self.mode and not self.picked and not self.marked)) and op in ('late_peak','ease','linear','copy','paste','reverse','hold','bounce','elastic','batch','copyval','pasteval'):
            self.report({'INFO'},'请选择有动画的通道')
            return
        if op in GROUPED_EASE+('batch',):
            kw['grouped']=self.grouped_property(bpy.context.scene)
        if op=='property':
            path=kw['value']
            axis=kw['delta']
            scene=bpy.context.scene
            names=self.value_targets(bpy.context,self.obj,path)
            delta=kw.pop('relative',None)
            if len(names)>1:
                try:
                    for n in names:
                        ob=scene.objects[n]
                        guard(ob)
                        if fx.blocked(ob,path,axis):raise ValueError('请先解除该通道的表达式')
                except ValueError as exc:
                    self.report({'WARNING'},str(exc))
                    return {'CANCELLED'}
                for n in names:
                    args=dict(kw,grouped=(n,path) not in self.axes)
                    if delta is not None:args['x']=getattr(scene.objects[n],path)[axis]+delta
                    bpy.ops.pm.edit(cmd=op,name_id=n,**args)
                bpy.ops.ed.undo_push(message='PotatoKey · 修改属性值')
                self.redraw_views()
                return {'FINISHED'}
        result=bpy.ops.pm.edit(cmd=op,name_id=self.obj,idx=self.idx,key=self.key,**kw)
        if 'FINISHED' in result and op not in ('copy','copyval'):
            bpy.ops.ed.undo_push(message='PotatoKey · '+op)
        return result
    def redraw_views(self):
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type in {'VIEW_3D','PROPERTIES','OUTLINER','DOPESHEET_EDITOR','GRAPH_EDITOR','NLA_EDITOR','NODE_EDITOR'}:
                    area.tag_redraw()

    def finish_graph_drag(self,gesture,message):
        if self.lock_height and gesture.range:self.lock_height=(self.mode,*gesture.range)
        if self.smart_fit:
            if self.key_drag and (not self.framing.selection or self.framing.implicit):
                # A direct drag selects the point implicitly. Keep the overview
                # until the next explicit selection, including subsequent drags.
                self.framing.implicit=frozenset(self.marked)
            self.framing.selection=frozenset(self.marked)
            if gesture.range:self.framing.hold(gesture.range)
        elif self.fitted():pass
        elif self.mode==2:
            self.speed_view=(self.graph_scope.copy(),self.left,self.length,gesture.range[1],'drag')
        elif self.mode==1:
            self.value_view=(self.graph_scope.copy(),self.left,self.length,*gesture.range,'drag')
        bpy.ops.ed.undo_push(message=message)

    def sync_handle(self,preview=False):
        grip=self.handle_drag or (self.key_drag if isinstance(self.key_drag,(KeyDrag,SpeedDrag)) else None)
        owners=grip.owners if grip else {self.obj,*(v[0] for v in self.marked)}
        for name in owners:
            ob=bpy.context.scene.objects.get(name)
            if ob:fx.sync_samples(ob)
        # FCurve.update() already tags the action. Blender evaluates it before
        # the next draw, even with multiple mouse samples in one refresh.
        # Flush explicitly on release/rollback and for other kinds of edits.
        if not (preview and grip):bpy.context.view_layer.update()
        spatial.sync_camera_gizmo(bpy.context.view_layer.objects.active)
        if preview:
            # Keep the graph and 3D feedback live. The other editors get one
            # explicit refresh on confirmation or rollback, not per mouse sample.
            self.reg.tag_redraw()
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type!='VIEW_3D':continue
                    if not grip:
                        area.tag_redraw()
                        continue
                    # A graph or timeline edit changes the scene. Keep all 3D
                    # windows (including quad views) live without repainting
                    # their headers and sidebars on every pointer sample.
                    for region in area.regions:
                        if region.type=='WINDOW':region.tag_redraw()
        else:self.redraw_views()

    def rollback(self):
        self.seek_drag=None
        self.restore_box_objects(bpy.context)
        self.box_preview=None
        edit=self.adjustment
        self.adjustment=None
        if edit and edit.backup is not None:
            try:
                edit.restore()
                self.sync_handle()
            except (ValueError,RuntimeError,ReferenceError):traceback.print_exc()
        if self.key_drag:
            keys=self.key_drag
            self.key_drag=None
            self.marked=keys.selection
            try:
                keys.restore()
                self.sync_handle()
            except (ReferenceError,RuntimeError,ValueError):traceback.print_exc()
        gesture=self.handle_drag
        self.handle_drag=None
        if gesture:self.reuse_page=True
        if gesture and gesture.changed:
            try:
                gesture.restore()
                self.sync_handle()
            except (ReferenceError,RuntimeError,ValueError):traceback.print_exc()
        curves_=self.curve_live
        self.curve_live={}
        for preview in curves_.values():
            try:preview.restore()
            except (ReferenceError,RuntimeError,ValueError):traceback.print_exc()
        states=self.live
        self.live=self.reach=None
        if not states:return
        for state in states.values():self.restore_preview(state)
        self.redraw_views()

    def restore_preview(self,state):
        obj,old,hidden,selected,slots=state
        try:
            for (path,i),v in old.items():getattr(obj,path)[i]=v
            if hidden is not None:
                if obj.hide_viewport!=hidden[1]:obj.hide_viewport=hidden[1]
                if obj.hide_get()!=hidden[0]:obj.hide_set(hidden[0])
            if selected and not obj.select_get() and not obj.hide_get():obj.select_set(True)
            if callable(slots):
                slots()
            elif slots is not None:
                obj.show_transparent=self.transparent_before
                made=[slot.material for slot in obj.material_slots if slot.material and all(slot.material!=mat for _,mat in slots)]
                if not slots and made:obj.data.materials.pop(index=0)
                for slot,(link,mat) in zip(obj.material_slots,slots):
                    if slot.material!=mat:
                        slot.material=mat if link=='OBJECT' else None
                        slot.link=link
                for mat in made:
                    if not mat.users:bpy.data.materials.remove(mat)
        except (ReferenceError,RuntimeError):traceback.print_exc()

    def targets(self,ctx,name,editable=False):
        names=self.layers if name in self.layers else [name]
        return [n for n in names if n in self.filtered_layers and (o:=ctx.view_layer.objects.get(n))
                and (not editable or o.is_editable and not o.pm_lock)]

    def parent_layers(self,ctx,name,target):
        names=self.targets(ctx,name,True)
        if names and target not in names:self.layer_edit('layers_parent',name,value=json.dumps([names,target]))

    def mark_shy(self,ctx,name):
        names=self.targets(ctx,name)
        self.layer_edit('layers_shy',name,value=json.dumps(names),delta=int(not ctx.scene.objects[name].pm_shy))
        if self.hide_shy:self.filter_shy(ctx)

    def filter_shy(self,ctx):
        # Keep Blender selection, viewport visibility and render flags intact.
        hidden={ob.name for ob in ctx.view_layer.objects if ob.pm_shy}
        focused=folders.find(ctx,self.isolated) if self.isolated else None
        if focused and all(ob.pm_shy for ob in focused.members()):self.isolated=folders.ROOT
        self.layers=[n for n in self.layers if n not in hidden]
        self.marked={k for k in self.marked if k[0] not in hidden}
        self.picked=[k for k in self.picked if k[0] not in hidden]
        self.graph_scope={k for k in self.graph_scope if k[0] not in hidden}
        if self.obj in hidden:self.focus_layers(self.layers)
        self.native_selection=self.selection_state(ctx)

    def toggle_shy(self,ctx):
        self.hide_shy=not self.hide_shy
        if self.hide_shy:
            self.shy_scenes.add(self.scene_id)
            self.filter_shy(ctx)
        else:
            self.shy_scenes.discard(self.scene_id)
            self.native_selection=None
        self.area.tag_redraw()

    def delete_layers(self,ctx):
        if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing:return
        picks={f.uid for f in folders.chosen(self,ctx)}
        if not self.layers:
            if picks and folders.prune(ctx,picks):
                self.folder_picks=set()
                folders.finish(self,'删除分组')
            elif picks:self.say('分组里还有没显示的图层，没有删除')
            return
        targets=[ctx.view_layer.objects[n] for n in self.targets(ctx,self.layers[-1],True)]
        if not targets:return
        removed={o.name for o in targets}
        mattes={src.name for o in targets if matte.UID in o and (src:=matte.source(matte.modifier(o)))}
        deleted_solo={o.session_uid for o in targets} & self.solo
        with ctx.temp_override(selected_objects=targets,selected_editable_objects=targets):
            status=bpy.ops.object.delete('EXEC_DEFAULT',False,use_global=False,confirm=False)
        if 'FINISHED' not in status:return
        removed.difference_update(ctx.scene.objects.keys())
        if not removed:return
        for name in mattes:matte.restore_source(ctx,ctx.scene.objects.get(name))
        if deleted_solo:
            if self.solo-deleted_solo:self.apply_solo(ctx,self.solo-deleted_solo)
            else:self.end_solo()
        self.opened.difference_update(removed)
        self.extra.difference_update(removed)
        self.transform_closed.difference_update(removed)
        for n in removed:self.filt.pop(n,None)
        for k in list(self.editors):
            if k[0] in removed:del self.editors[k]
        if self.editor and self.editor.token[0] in removed:self.editor=None
        for attr in ('axes','sections_closed','folded_expr'):
            setattr(self,attr,{k for k in getattr(self,attr) if k[0] not in removed})
        if picks:
            folders.prune(ctx,picks)
            self.folder_picks=set()
            folders.stale=True
        self.focus_layers([n for n in self.layers if n not in removed])
        self.native_selection=self.selection_state(ctx)
        self.hot=None
        bpy.ops.ed.undo_push(message='PotatoKey · Delete Layers')
        self.redraw_views()

    def choose_strip(self,ctx,args):
        """A plain click inside a larger selection leaves only the clicked row."""
        if len(args)>3:
            folder=folders.find(ctx,args[3])
            if folder:folders.select(self,ctx,next(n for n in folders.current(self,ctx).walk() if n.uid==folder.uid))
        else:self.choose_layer(ctx,args[1],False)

    def arrange(self,ctx,where):
        if not (self.layers or self.folder_picks):return
        picks=set(self.folder_picks)
        if isinstance(where,str):
            jobs=folders.nudge(self,ctx,where)
            moved=()
        else:
            moved,target,seq,shown=where
            jobs=[(moved,target,seq)]
        if not jobs:return
        self.layer_edit('layers_regroup',self.layers[-1] if self.layers else ctx.view_layer.objects[0].name if ctx.view_layer.objects else '',value=json.dumps(jobs))
        self.folder_picks=picks
        folders.stale=True
        self.redraw_views()
        if not moved:return
        self.native_selection=self.selection_state(ctx)
        moved=[n for n in moved if isinstance(n,str)]
        self.peek.difference_update(moved)
        if shown==folders.ROOT or self.folder_open.get(shown):
            self.peek.update(moved)
            self.reveal=True

    def stack_drop(self,y):
        return folders.drop(self,bpy.context,y)

    def strip_shift(self,scene,side,name):
        if side=='move' or not self.strip_units:return self.offset
        return folders.shifted(self,scene,side,self.offset).get(name,0)

    def strip_group(self,scene,name):
        self.strip_units=()
        if name not in self.layers:return (name,)
        return tuple(n for n in self.layers if n!=name and n in self.filtered_layers
                     and scene.objects.get(n) and not scene.objects[n].pm_lock)+(name,)

    def preview(self,ctx,args):
        cmd,name=args[:2]
        if self.live is None:
            if cmd!='value':
                group=[ctx.scene.objects[n] for n in self.move_names]
                modes,kept=motion.mobility(group,ctx.scene,cmd)
                if not modes:raise ValueError(next(iter(kept.values())))
                data=motion.carried({ob:1 for ob in group if ob.name in modes},ctx.scene)[0] if cmd=='move' else {}
                self.reach=modes,data.keys()
            self.live={}
        for target in (self.value_targets(ctx,name,args[2]) if cmd=='value' else self.reach[0]):
            self.preview_object(ctx,args,target)
        if cmd=='value' and self.mode:
            _,_,path,axis=args
            for target in self.live:
                if target not in self.curve_live:
                    self.curve_live[target]=ValuePreview(ctx.scene.objects[target],path,axis,ctx.scene.frame_current_final,
                                                         (target,path) not in self.axes)
                self.curve_live[target].write()
            ctx.view_layer.update()
        self.redraw_views()

    def preview_object(self,ctx,args,name):
        cmd=args[0]
        obj=ctx.scene.objects[name]
        scene=ctx.scene
        if name not in self.live:
            if cmd=='value':guard(obj)
            slots=None
            if cmd=='value' and args[2]=='color':
                slots=comps.opacity(obj) if comps.is_layer(obj) else [(v.link,v.material) for v in obj.material_slots]
            self.live[name]=(obj,{},(obj.hide_get(),obj.hide_viewport) if cmd!='value' else None,obj.select_get(),slots)
            if isinstance(slots,list):
                self.transparent_before=obj.show_transparent
                opacity(obj)
        _,old,hidden,_,_=self.live[name]
        def assign(path,i,value):
            vec=getattr(obj,path)
            if (path,i) not in old:old[path,i]=vec[i]
            vec[i]=value
        if cmd=='value':
            path,axis=args[2:]
            value=old.get((path,axis),getattr(obj,path)[axis])+self.pending-self.initial
            if scale_linked(obj,path):
                base=tuple(old.get((path,i),v) for i,v in enumerate(getattr(obj,path)))
                for i,v in enumerate(proportional_scale(base,axis,value)):assign(path,i,v)
            else:assign(path,axis,value)
        else:
            a,b=span(obj,scene)
            t=scene.frame_current+scene.frame_subframe
            if cmd=='move':
                valid={v[0] for v in props(obj)}
                for c in object_curves(obj):
                    if c.data_path in valid and not c.mute:
                        assign(c.data_path,c.array_index,c.evaluate(t-self.offset))
            hidden=False
            if self.reach[0][name]!='span':
                if driven(obj,'hide_viewport'):return
                # Its own visibility stays in charge inside the strip.
                track=next((c for c in curves(obj) if c.data_path=='hide_viewport'),None)
                if not track:hidden=self.live[name][2][1]
                elif not made(obj,track) and track.keyframe_points:
                    if cmd=='move':hidden=track.evaluate(t-self.offset)>=.5
                    else:hidden=[k.co.y for i,k in enumerate(track.keyframe_points) if not i or k.co.x<=t][-1]>=.5
            if cmd!='right':a+=self.strip_shift(scene,cmd,name)
            if cmd!='left':b+=self.strip_shift(scene,cmd,name)
            # A clipped object may already be disabled by its original visibility curves.
            hide=hidden or t<a or t>=b+1
            if obj.hide_viewport!=hide:obj.hide_viewport=hide

    def recover(self,ctx,kind):
        self.play_preview=self.zoom_preview=self.zoom_seed=None
        traceback.print_exc()
        count=self.failures.get(kind,0)+1
        self.failures[kind]=count
        try:
            if self.drag:
                args=self.drag[0]
                if args[0]=='switch':args[1].finish(self,ctx,True)
                elif args[0]=='divider':self.panel_width=args[1]
                elif args[0]=='row_height':self.row_height=args[1]
                elif args[0] in _column_fields:self.resize_column(ctx,args[0])
                elif args[0]=='graph_pan':self.left,self.length,self.lock_height=args[1],args[2],args[4]
                elif args[0]=='zoom':self.left,self.length,self.scroll,self.row_height=args[1:5]
                elif args[0]=='pan':self.left,self.scroll=args[1:3]
                elif args[0]=='scroll':self.scroll=args[1]
            self.rollback()
            if spatial.drag:spatial.cancel()
            if anchors.state:anchors.close()
            self.drag=self.popup=self.hot=self.number_edit=self.renaming=None
            self.drag_warning=self.box_original=self.snap_target=self.drop_line=None
            self.move_names=()
            self.tip_due=0.
            if self.editor:self.editor.focus=self.editor.drag=False
            self.set_divider_cursor(False)
            if count<3:
                self.say('操作已取消，请重试')
                return {'RUNNING_MODAL'}
        except Exception:
            traceback.print_exc()
        self.stop()
        self.report({'WARNING'},language.native('连续出错，请重新打开 PotatoKey'))
        return {'FINISHED'}

    def modal(self,ctx,e):
        if runner!=self or not self.handle:return {'FINISHED'}
        try:
            if ctx.window!=self.win:return {'PASS_THROUGH'}
            if self.area not in list(ctx.screen.areas) or self.area.type!='DOPESHEET_EDITOR' or self.area.ui_type!='TIMELINE':
                self.stop()
                return {'FINISHED'}
            if self.solo and not e.type.startswith('TIMER'):self.check_solo(ctx)
            self.sync_scene(ctx)
            self.observe_auto_key(ctx.scene)
            if not self.drag and workarea.sync(ctx.scene):self.redraw_views()
            result=self.event(ctx,e)
            if not e.type.startswith('TIMER'):self.failures.pop('event',None)
            return result
        except Exception:
            return self.recover(ctx,'event')
    def event(self,ctx,e):
        s=ctx.scene
        x,y=e.mouse_x-self.reg.x-getattr(self,'pad',0),e.mouse_y-self.reg.y
        x,y=x/self.unit,y/self.unit
        previous_x=self.mouse[0] if self.seek_drag else None
        self.mouse=x,y
        self.mouse_at=e.mouse_x,e.mouse_y
        run={'RUNNING_MODAL'}
        pas={'PASS_THROUGH'}
        if e.type.startswith('TIMER'):return pas
        if self.zoom_seed and e.type in ('LEFTMOUSE','RIGHTMOUSE','WINDOW_DEACTIVATE'):
            on_scrollbar=self.gutter and self.far<=x<self.full and 0<=y<self.bounds[3]
            if e.type!='LEFTMOUSE' or not on_scrollbar:self.zoom_seed=None
        if self.zoom_preview and e.type not in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE','WHEELUPMOUSE',
                'WHEELDOWNMOUSE','NUMPAD_PLUS','NUMPAD_MINUS','EQUAL','MINUS'):
            self.zoom_preview=None
        # Shortcuts, native outliner edits and header actions may change
        # visibility, selection or row order without changing the frame.
        if self.play_preview and e.value in ('PRESS','DOUBLE_CLICK','RELEASE'):
            self.play_preview=None
        self.reuse_page=False
        if self.mode and e.type!='MOUSEMOVE':self.framing.layer_page=None
        inside=0<=x<getattr(self,'full',self.reg.width) and 0<=y<self.H
        # Modal events arrive from the entire window. Only a press on our own canvas
        # pauses playback. Let this same press select, edit or start scrubbing as usual.
        if inside and e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
            self.pause_playback()
        if self.naming:
            # A marker left without a name goes away.
            marker=self.scene_marker(s)
            if marker and not marker.camera and not marker.name.strip():
                self.naming=False
                self.delete_markers(ctx)
            elif e.value in ('PRESS','DOUBLE_CLICK'):self.naming=False
        self.renaming=None      # Its field is closed, or this event would not come here.
        if self.menu_open:
            self.menu_open=False
            self.area.tag_redraw()
        if self.tip_due:
            self.tip_due=0.
            if self.tip_rect:self.reg.tag_redraw()
        if anchors.state:return run if anchors.event(self,ctx,e) else pas
        if spatial.drag and spatial.event(ctx,e):return run
        previous_click=self.last_graph_click
        if e.type=='WINDOW_DEACTIVATE' or e.value in ('PRESS','DOUBLE_CLICK') and e.type not in ('U','S','E'):
            self.last_filter=None
        if e.value in ('PRESS','DOUBLE_CLICK') or e.type=='WINDOW_DEACTIVATE':
            self.last_graph_click=None
            self.drag_warning=None
            self.search_closed=False
        ready=hasattr(self,'R') and self.width>=460 and self.H>=(161 if self.mode else 68)
        if spatial.picked and (e.type=='WINDOW_DEACTIVATE' or (inside and e.type=='LEFTMOUSE' and e.value=='PRESS')):spatial.choose(None,())
        if not ready:self.number_edit=None
        closing=()
        if ready and not self.mode and not self.drag and not self.popup and e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
            target=self.pick_at(x,y)
            # Blur can remove an editor when its text was cleared. Remember
            # the visible row before committing so this press won't reopen it.
            if target and (target[0]=='expr_fold' or e.alt and target[0] in ('insert','channel_key')):
                closing=tuple(ed for ed in self.editors.values() if ed.matches(target[1:]))
            if target and target[0].startswith('code_'):
                ed=self.editors.get(target[-1])
                if ed and ed!=self.editor:
                    if self.editor and self.editor.focus:self.editor.apply(self,ctx)
                    self.editor=ed
        if self.editor and not self.drag and not self.popup and ready and not self.mode:
            if self.editor.event(self,ctx,e,x,y):
                self.area.tag_redraw()
                return run
        # Committing an animated field on blur may itself create the key
        # the user just requested. Don't toggle that new key straight off.
        adding_on_blur=False
        if self.number_edit:
            if e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
                target=self.pick_at(x,y)
                if target and target[0]=='channel_key' and target[1:]==self.number_edit.token[1:] and s.objects.get(target[1]):
                    now=s.frame_current+s.frame_subframe
                    adding_on_blur=not any(abs(k.co.x-now)<.0001 for fc in animated(s.objects[target[1]])
                            if (fc.data_path,fc.array_index)==target[2:] for k in fc.keyframe_points)
                if target and target[0] in ('insert','key_button') and s.objects.get(target[1]):
                    adding_on_blur=not self.row_keys(s,*target[1:])
            if self.number_input(ctx,e,x,y):return run
        if ready and not self.popup and not self.drag and self.toolbox.event(self,ctx,e,x,y):
            self.set_divider_cursor(self.toolbox.edge,self.toolbox.pointer(x,y))
            self.hot=None
            self.area.tag_redraw()
            return run
        if self.drag and self.drag[0][0] in (*_column_fields,'row_height'):
            (name,prior,initial),ox,oy=self.drag
            if not ready or e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                if name=='row_height':self.row_height=prior
                else:self.resize_column(ctx,name)
                self.drag=None
            elif e.type in ('MOUSEMOVE','LEFTMOUSE'):
                dx,dy=x-ox,y-oy
                distance=max(abs(dx),abs(dy))
                release=e.type=='LEFTMOUSE' and e.value=='RELEASE'
                if name!='row_height':
                    self.resize_column(ctx,name,dx,release)
                    if release and distance<2:self.layout_click=(name,time.monotonic(),x,y)
                else:
                    delta=dx if abs(dx)>abs(dy) else -dy
                    self.adjust_layout(ctx,name,prior+delta/3,release)
                if release:
                    self.drag=None
                    if distance<2 and name=='row_height':self.layout_menu(ctx)
            self.area.tag_redraw()
            return run
        if self.drag and self.drag[0][0]=='scroll':
            (_,prior,grip),ox,oy=self.drag
            if not ready or e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                self.scroll=prior
                self.drag=None
            elif e.type in ('MOUSEMOVE','LEFTMOUSE'):
                if y!=oy or e.type=='MOUSEMOVE':self.scroll_to(y-grip)
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':self.drag=None
            self.area.tag_redraw()
            return run
        if self.drag and self.drag[0][0]=='divider':
            (_,prior,initial),ox,oy=self.drag
            if not ready or e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                self.panel_width=prior
                self.drag=None
                self.set_divider_cursor(False)
            elif e.type in ('MOUSEMOVE','LEFTMOUSE'):
                if abs(x-ox)>=1 or self.panel_width!=prior:
                    self.panel_width=round(fit_width(initial+x-ox,self.width))
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    if self.panel_width!=prior:
                        channel_width(ctx.preferences,self.panel_width)
                    elif math.hypot(x-ox,y-oy)<3:
                        self.divider_click=time.monotonic(),x,y
                    self.drag=None
                    self.set_divider_cursor(False)
            self.area.tag_redraw()
            return run
        near=(ready and inside and not self.drag and not self.popup
              and e.type!='WINDOW_DEACTIVATE' and -5<=x-self.L<=4)
        # Give a strip's in-point priority on the canvas side of the divider.
        if near and x>=self.L and self.marker_at(s,x,y):near=False
        if near and x>=self.L and not self.mode:
            near=not any(a[0] in ('left','right','folder_left','folder_right') and i<=x<i+w and j<=y<j+h for i,j,w,h,a in self.hit)
        pointer=None
        prior=self.hot
        self.hot=None
        if self.mode and e.type=='MOUSEMOVE':self.framing.aiming=False
        if ready and not near and inside and not self.popup and e.type!='WINDOW_DEACTIVATE':
            if not self.drag:
                self.hot=('scroll',) if self.gutter and x>=self.far and y<self.bounds[3] else self.pick_at(x,y)
                if (self.mode and e.type=='MOUSEMOVE' and self.hot and
                        (self.hot[0]=='key' or self.hot[0] in HANDLES)):
                    # A little hand movement just after releasing a key must
                    # not freeze a fit halfway. Deliberate aiming still holds it.
                    frame=self.framing
                    frame.aiming=not (frame.origin and frame.pointer and math.dist(frame.pointer,(x,y))<3.)
                if not self.hot and self.mode and x>=self.L:
                    segment=self.nearest_segment(x,y)
                    if segment:self.hot=('curve',*segment)
            target=self.drag[0] if self.drag else self.hot
            if target and not (self.drag and (e.value=='RELEASE' or e.type in ('ESC','RIGHTMOUSE'))):
                op=target[0]
                if op in ('left','right','folder_left','folder_right'):
                    if self.drag or op[0]=='f' or target[1]==self.obj or target[1] in self.layers:pointer='MOVE_X'
                elif op in ('value','channel_value','work_in','work_out','work_move'):pointer='MOVE_X'
                elif op in _column_fields:pointer='MOVE_X'
                elif op=='row_height':pointer='MOVE_Y'
                elif op in ('search','code_text'):pointer='TEXT'
                elif op=='marquee':pointer='CROSSHAIR'
                elif op=='pan':pointer='SCROLL_XY' if target[3] else 'SCROLL_Y'
                elif op=='zoom':pointer='SCROLL_XY' if target[5] and target[6] else 'SCROLL_X' if target[5] else 'SCROLL_Y'
                elif op=='graph_pan':pointer='SCROLL_XY'
        if (e.type=='MOUSEMOVE' and self.hot and not ctx.screen.is_animation_playing
                and (interaction.tip_for(self.hot) or self.mode and self.graph_tips and self.hot[0] in ('curve','key'))):
            self.tip_due=time.monotonic()+.38
            if not bpy.app.timers.is_registered(probe_redraw):
                bpy.app.timers.register(probe_redraw,first_interval=.39)
        else:self.tip_due=0.
        if prior and not self.hot:self.area.tag_redraw()
        self.set_divider_cursor(near,pointer)
        if near and e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
            self.last_name_click=('',0.,0.,0.)
            prev=self.divider_click
            self.divider_click=None
            if e.value=='DOUBLE_CLICK' or (prev and time.monotonic()-prev[0]<ctx.preferences.inputs.mouse_double_click_time*.001
                                          and math.hypot(x-prev[1],y-prev[2])<4):
                self.panel_width=channel_width(ctx.preferences,0)
                self.set_divider_cursor(False)
            else:self.drag=('divider',self.panel_width,self.L),x,y
            self.area.tag_redraw()
            return run
        if e.type=='LEFTMOUSE' and e.value=='PRESS':self.divider_click=None
        if self.popup:
            if not (0<=x<self.full and 0<=y<self.H):
                if e.value=='PRESS' or e.type=='WINDOW_DEACTIVATE':
                    self.search_closed=e.type=='LEFTMOUSE' and console.searching(self)
                    self.popup=None
                    self.area.tag_redraw()
                return pas
            self.popup_event(e,x,y)
            return run
        if not self.drag and not inside:
            if anchors.event(self,ctx,e):return run
            path_keys.remember(ctx,e)
            if spatial.event(ctx,e):return run
            if (ctx.mode=='OBJECT' and e.type in ('BACK_SPACE','DEL') and e.value=='PRESS'
                    and not (e.ctrl or e.alt or e.shift or e.oskey)):
                # Modal context stays on the timeline. Hit-test the actual viewport,
                # excluding overlapping toolbars and sidebar fields.
                for area in ctx.screen.areas:
                    if area.type!='VIEW_3D':continue
                    regions={reg.type for reg in area.regions if reg.width>1 and reg.height>1
                             and reg.x<=e.mouse_x<reg.x+reg.width and reg.y<=e.mouse_y<reg.y+reg.height}
                    if 'WINDOW' not in regions or regions & {'UI','TOOLS','HEADER','TOOL_HEADER'}:continue
                    if e.is_repeat:return run
                    self.track_names(ctx.view_layer.objects)
                    self.sync_selection(ctx)
                    if self.marked or self.picked or self.prop or self.tag_selection:return run
                    if self.layers or folders.chosen(self,ctx):
                        self.delete_layers(ctx)
                        return run
                    break
            if e.type=='LEFTMOUSE' and ctx.mode=='OBJECT' and any(
                    region.type=='WINDOW' and region.x<=e.mouse_x<region.x+region.width
                    and region.y<=e.mouse_y<region.y+region.height
                    for area in ctx.screen.areas if area.type in {'VIEW_3D','OUTLINER'} for region in area.regions):
                # The viewport handles the click after this modal operator.
                # Read the resulting selection on redraw, including a repeat
                # click on an object already active in the viewport.
                if e.value=='RELEASE':self.viewport_click=True
                self.reg.tag_redraw()
            return pas
        if ready and not self.drag and self.hot==('scroll',):
            if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
                self.begin_navigation(rows_only=True)
                self.scroll=max(0,min(self.layer_count-self.page_count,self.scroll+(-3 if e.type=='WHEELUPMOUSE' else 3)))
                self.area.tag_redraw()
                return run
            if e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
                self.begin_navigation(rows_only=True)
                prior=self.scroll
                thumb,size=self.scroll_thumb()
                if not thumb<=y<=thumb+size:
                    # Click the track to jump there and keep dragging.
                    self.scroll_to(y-size/2)
                    thumb=self.scroll_thumb()[0]
                self.last_name_click=('',0.,0.,0.)
                self.drag=('scroll',prior,y-thumb),x,y
                self.area.tag_redraw()
                return run
            if e.type in ('LEFTMOUSE','RIGHTMOUSE'):return run
        if ready and not self.drag and e.value in ('PRESS','DOUBLE_CLICK'):
            if e.type in ('LEFTMOUSE','RIGHTMOUSE'):
                token=self.marker_at(s,x,y)
                if token:
                    self.select_marker(ctx,e,token)
                    return run
                self.tag_selection=None
                if e.type=='RIGHTMOUSE' and self.L<=x<self.R and self.bounds[3]<=y<self.bounds[3]+20:
                    def draw(menu,context):
                        menu.layout.operator('pm.command',text='重置工作区范围').cmd='reset_work'
                        menu.layout.operator('pm.command',text='停用预览范围' if s.use_preview_range else '启用预览范围').cmd='work'
                    self.open_menu(draw)
                    return run
            elif e.type=='ESC' and self.tag_selection:
                if e.is_repeat:return run
                self.tag_selection=None
                self.area.tag_redraw()
                return run
            elif self.tag_selection is not None and e.type in ('DEL','BACK_SPACE'):
                if not (e.is_repeat or e.alt or e.ctrl or e.shift or e.oskey):self.delete_markers(ctx)
                return run
            elif e.type in ('A','F2','ONE','TWO','THREE','U','E','S','P','R','T','Z'):
                self.tag_selection=None
        if inside and ready and not self.drag and e.value=='PRESS':
            if console.pressed(ctx,e):
                if not e.is_repeat:console.begin(self,ctx)
                return run
            if e.type=='N' and e.shift and not (e.ctrl or e.alt or e.oskey):
                if not e.is_repeat:toolbox.toggle(self,ctx)
                return run
            if e.alt and not e.shift and e.type in ('C','V'):
                kind='curve' if e.ctrl or e.oskey else 'value'
                if not e.is_repeat:self.clipboard_part(ctx,('copy_' if e.type=='C' else 'paste_')+kind)
                return run
            if e.ctrl or e.oskey:
                tool={('D',False,False):'duplicate',('D',True,False):'split_layer',('Y',True,True):'controller',
                      ('HOME',False,True):'pivot:XZ:4',('V',True,False):'keys_offset',
                      ('R',False,True):'time_reverse',
                      ('G',False,False):'folder:new',('G',True,False):'folder:out'}.get((e.type,e.shift,e.alt))
                if tool:
                    if not e.is_repeat:self.command(ctx,tool)
                    return run
                if e.type=='SPACE' and not (e.shift or e.alt):
                    if not e.is_repeat:console.begin(self,ctx)
                    return run
            elif e.type in ('SLASH','C','D') and not (e.shift or e.alt):
                if not e.is_repeat:
                    if e.type=='SLASH':console.begin(self,ctx)
                    else:toolbox.toggle(self,ctx,'curves' if e.type=='C' else 'align')
                return run
            if e.type in ('U','E','S') and not (e.shift or e.ctrl or e.alt or e.oskey):
                workflow.shortcut(self,ctx,e)
                return run
            comp_action=comps.shortcut(e)
            if comp_action:
                if not e.is_repeat:self.command(ctx,'comp:'+comp_action)
                return run
        if e.type=='ESC' and e.value=='PRESS' and not self.drag:
            if e.is_repeat:return run
            if self.marked or self.picked or self.prop:
                layers=list(dict.fromkeys([*self.layers,*(n for n,_,_ in self.picked),
                                           *(k[0] for k in sorted(self.marked)),self.obj]))
                self.clear_curves()
                self.focus_layers([n for n in layers if n and n!=self.obj and s.objects.get(n)]
                                  +([self.obj] if self.obj and s.objects.get(self.obj) else []))
            elif self.layers or self.obj:self.clear_layer(ctx)
            self.area.tag_redraw()
            return run
        if self.drag and self.drag[0][0]=='switch':
            stroke=self.drag[0][1]
            cancel=not ready or e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE')
            release=e.type=='LEFTMOUSE' and e.value=='RELEASE'
            if not cancel and (release or e.type=='MOUSEMOVE'):stroke.move(self,ctx,y)
            if cancel or release:
                self.drag=None
                stroke.finish(self,ctx,cancel)
            return run
        if not ready:
            if self.drag:
                self.rollback()
                self.drag=None
            return run
        ratio=self.length/max(1,self.R-self.L)
        fr=self.left+(x-self.L)*ratio
        if self.seek_drag and e.type=='MOUSEMOVE':
            # A pixel move inside the same frame changes nothing on the ruler.
            # Keep hover feedback live when crossing into the layer panel.
            moved=self.seek(ctx,fr,e.shift)
            if moved or min(previous_x,x)<=self.L:
                self.reg.tag_redraw()
            return run
        if not self.drag and e.type=='MOUSEMOVE' and ctx.screen.is_animation_playing:
            # The next frame already repaints hover feedback.
            return pas
        if (self.mode and self.graph_page and self.L<=x<self.far and self.bounds[1]<=y<self.bounds[3]
                and not self.popup and not self.toolbox.inside(x,y)
                and e.type in ('MOUSEMOVE','LEFTMOUSE') and not self.key_drag and not self.handle_drag
                and (not self.drag or self.drag[0][0] in ('graph_press','marquee','key'))):
            self.reuse_page=True
        if e.type=='MOUSEMOVE':self.reg.tag_redraw()
        else:self.area.tag_redraw()
        if e.type=='LEFTMOUSE' and self.mode and x>=self.L:self.graph_press=True
        if self.drag:
            args,ox,oy=self.drag
            cmd=args[0]
            self.snap_target=self.snap_row=None
            self.offset=round((x-ox)*ratio)
            if cmd=='graph_pan':
                _,left,length,limits,lock,zoom=args
                mode,low,high=limits
                if e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                    self.left,self.length,self.lock_height=left,length,lock
                    self.drag=None
                elif e.type in ('MOUSEMOVE','MIDDLEMOUSE'):
                    pixels=max(1,self.H-RULER_HEIGHT-84)
                    if zoom:
                        # Zoom about the invocation point, matching View2D.
                        dx,dy=stretch(x-ox,4),stretch(y-oy,10)
                        self.stretch_time(left,length,ox,dx)
                        height_range=min(1e12,max(1e-7,(high-low)/dy))
                        low+=(oy-58)*(high-low-height_range)/pixels
                        high=low+height_range
                    else:
                        self.left=left-(x-ox)*ratio
                        shift=(y-oy)*(high-low)/pixels
                        low,high=low-shift,high-shift
                    if high>low and (zoom or y!=oy):self.lock_height=(mode,low,high)
                    else:self.lock_height=lock
                    if e.type=='MIDDLEMOUSE' and e.value=='RELEASE':self.drag=None
                return run
            if cmd=='zoom':
                # Ctrl and the middle button, as in Blender's own editors: sideways time, up and down the rows.
                self.offset=0
                _,left,length,scroll,height,sideways,tall=args
                if e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                    self.left,self.length,self.scroll,self.row_height,self.drag=left,length,scroll,height,None
                elif e.type in ('MOUSEMOVE','MIDDLEMOUSE'):
                    done=e.type=='MIDDLEMOUSE' and e.value=='RELEASE'
                    if sideways:self.stretch_time(left,length,ox,stretch(x-ox,4))
                    if tall:
                        self.adjust_layout(ctx,'row_height',height*stretch(y-oy,10),done and self.row_height!=height)
                        # The row under the pointer stays there, as far as the list allows.
                        depth=max(0,self.bounds[3]-oy)
                        self.scroll=max(0,round(scroll+depth/height-depth/self.row_height))
                    if done:self.drag=None
                return run
            if cmd=='pan':
                # The hand moves the whole sheet; over the layer list only rows move.
                self.offset=0
                _,left,scroll,sideways=args
                if e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                    self.left,self.scroll,self.drag=left,scroll,None
                elif e.type in ('MOUSEMOVE','MIDDLEMOUSE'):
                    if sideways:self.left=left-(x-ox)*ratio
                    self.scroll=max(0,min(self.layer_count-self.page_count,scroll+round((y-oy)/self.row_height)))
                    if e.type=='MIDDLEMOUSE' and e.value=='RELEASE':self.drag=None
                return run
            if e.type in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                self.rollback()
                self.move_names=()
                self.drag=None
                return run
            if cmd=='tag_press':
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':self.drag=None
                if e.type!='MOUSEMOVE' or math.hypot(x-ox,y-oy)<4:return run
                args=args[1]
                cmd,name=args
                self.tag_selection=None
                if cmd.startswith('folder_'):
                    self.drag=None
                    folders.grab(self,ctx,{'folder_strip':'move','folder_left':'left','folder_right':'right'}[cmd],e,name,ox,oy)
                    return run
                self.move_names=self.strip_group(s,name)
                self.strip_click_only=len(self.move_names)>1
                if not self.strip_click_only:self.choose_layer(ctx,name,False)
                self.drag=args,ox,oy
            if cmd=='move' and not self.live and abs(y-oy)>max(6,abs(x-ox)):
                cmd='stack'
                args=(cmd,args[1],False,*args[3:])
                if len(args)<4 and all(args[1] in f.names() for f in folders.chosen(self,ctx)):self.folder_picks=set()
                self.drag=args,ox,oy
                self.drop_line=None
                self.move_names=()
            if cmd=='stack':
                self.offset=0
                if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
                    self.scroll=max(0,self.scroll+(-2 if e.type=='WHEELUPMOUSE' else 2))
                moved=abs(y-oy)>4 or self.drop_line is not None
                if moved:
                    self.last_name_click=('',0.,0.,0.)
                    index,self.drop_line=self.stack_drop(y)
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    self.drop_line=None
                    self.drop_folder=None
                    if moved and index is not None:self.arrange(ctx,index)
                    elif not moved and args[2]:self.choose_strip(ctx,args)
                return run
            if cmd=='channel_value':
                edit=self.adjustment
                _,name,path,axis=args
                release=e.type=='LEFTMOUSE' and e.value=='RELEASE'
                if edit.frame!=s.frame_current+s.frame_subframe or not s.objects.get(name):
                    self.rollback()
                    self.drag=None
                    return run
                if not release and e.type!='MOUSEMOVE':return run
                if not edit.moved and abs(x-ox)<2:
                    if release:
                        self.drag=self.adjustment=None
                        if self.shift_press:self.choose_property(ctx,name,path,axis,True)
                        else:
                            self.number_edit=NumberField(s.objects[name],path,axis,s.frame_current_final,edit)
                            self.set_divider_cursor(False)
                    return run
                try:
                    edit.moved=True
                    edit.travel=edit.clamp(edit.travel+(x-self.scrub_x)*edit.step*(.1 if e.shift else 1))
                    self.scrub_x=x
                    edit.apply(edit.travel)
                    self.sync_handle(not release)
                    if release:
                        if edit.backup is not None:
                            self.obj=name
                            if name not in self.layers:self.layers.clear()
                            self.focus(ctx,path,axis)
                            path_keys.seat_all(ctx.scene)
                            bpy.ops.ed.undo_push(message='PotatoKey · 修改属性值')
                        self.drag=self.adjustment=None
                except CHANNEL_ERRORS as exc:
                    self.rollback()
                    self.drag=None
                    self.report({'WARNING'},str(exc))
                return run
            if cmd=='sweep':
                _,frame,rows=args
                if frame!=s.frame_current+s.frame_subframe:
                    self.drag=None
                    return run
                release=e.type=='LEFTMOUSE' and e.value=='RELEASE'
                if e.type=='MOUSEMOVE' or release:
                    if math.hypot(x-ox,y-oy)>=3:self.sweep_moved=True
                    self.sweep_rows(s,y)
                if release:
                    self.drag=None
                    if rows:
                        name,path,axis=next(iter(rows))
                        self.obj=name
                        self.layers.clear()
                        # Click toggles only this row at the current time. A stroke
                        # stays additive even after returning to the starting row.
                        here=self.row_keys(s,name,path,axis) if len(rows)==1 and not self.sweep_moved else []
                        if here:self.delete_keys(ctx,here)
                        else:self.edit('insert_sweep',value=json.dumps(list(rows)))
                        self.focus(ctx,path,axis)
                        self.redraw_views()
                return run
            if cmd in ('work_in','work_out','work_move'):
                a,b=args[1:]
                if cmd=='work_in':a=max(-1048574,min(b,a+self.offset))
                elif cmd=='work_out':b=min(1048574,max(a,b+self.offset))
                else:
                    shift=max(-1048574-a,min(1048574-b,self.offset))
                    a,b=a+shift,b+shift
                self.work_preview=a,b
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    if (a,b)!=args[1:]:self.edit('work_bounds',value=json.dumps((a,b)))
                return run
            if cmd in ('tint','dash'):
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    if s.objects.get(args[1]):
                        self.set_divider_cursor(False)
                        if cmd=='dash':
                            if math.hypot(x-ox,y-oy)<6:
                                result=bpy.ops.pm.dash(layer=args[1],remove=defaults.dashed(s.objects[args[1]]),batch=True)
                                if 'FINISHED' in result:bpy.ops.ed.undo_push(message='PotatoKey · 虚线')
                        else:self.open_side_dialog(ctx,args[1],e,cmd)
                return run
            if cmd=='expr_menu':
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    if math.hypot(x-ox,y-oy)<5:
                        self.open_menu(lambda menu,context:fx.menu(menu.layout,args[1:]))
                return run
            if cmd in ('expr','code_drag'):
                if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
                    self.scroll+=-1 if e.type=='WHEELUPMOUSE' else 1
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    dst=args[1:]
                    hit=self.pick_at(x,y)
                    target=fx.row(hit)
                    if cmd=='code_drag':
                        ed=self.editor
                        if not ed:return run
                        if not target and hit and hit[0] in ('select','move','parent_field','link'):
                            target=(hit[1],dst[1],dst[2])
                        if not target or target==dst:
                            ed.error='请拖到另一图层或具体属性'
                            return run
                        try:
                            fx.prepare(s,dst,'',target)
                            expr=ref_text(dst,target)
                            if expr:
                                ed.anchor,ed.pos=0,len(ed.text)
                                ed.replace(expr)
                                ed.apply(self,ctx)
                            else:
                                if 'FINISHED' in bpy.ops.pm.expression('EXEC_DEFAULT',token=json.dumps(dst),target=json.dumps(target)):
                                    ed.original=ed.text='link'
                                    ed.anchor,ed.pos=0,4
                                    ed.error=''
                                    bpy.ops.ed.undo_push(message='PotatoKey · 属性绑定')
                        except Exception as exc:ed.error=str(exc)
                        return run
                    if math.hypot(x-ox,y-oy)<4:
                        bpy.ops.pm.expression('INVOKE_DEFAULT',token=json.dumps(dst))
                    elif target and target!=dst:
                        if 'FINISHED' in bpy.ops.pm.expression('EXEC_DEFAULT',token=json.dumps(dst),target=json.dumps(target)):
                            if self.editor and self.editor.token==dst:
                                self.editor.original=self.editor.text='link'
                                self.editor.anchor,self.editor.pos=0,4
                                self.editor.focus=False
                            bpy.ops.ed.undo_push(message='PotatoKey · 属性绑定')
                return run
            if cmd in ('link','matte_link'):
                if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
                    self.scroll+=-1 if e.type=='WHEELUPMOUSE' else 1
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.drag=None
                    target=self.drop_target(x,y)
                    if cmd=='matte_link':
                        names=matte.targets(self,ctx,args[1])
                        if math.hypot(x-ox,y-oy)<3:matte.picker(self,ctx,names)
                        elif target and target!=args[1]:matte.command(self,ctx,names,'bind',target)
                        return run
                    if target and target!=args[1]:self.parent_layers(ctx,args[1],target)
                    elif math.hypot(x-ox,y-oy)<3:
                        self.popup=('parent_field',args[1],x,y)
                        self.pop_scroll=0
                return run
            graph_edit=self.mode and (cmd=='key' or cmd in HANDLES)
            if graph_edit:
                motion_input=self.graph_motion
                confirm=motion_input.grab and e.type in ('LEFTMOUSE','RET','NUMPAD_ENTER') and e.value=='PRESS'
                release=confirm or (not motion_input.grab and e.type=='LEFTMOUSE' and e.value=='RELEASE')
                if e.type not in ('MOUSEMOVE','X','Y','LEFT_CTRL','RIGHT_CTRL','LEFT_SHIFT','RIGHT_SHIFT') and not release:return run
                dx,dy=motion_input.update(e,x,y,e.alt and not (cmd=='key' and self.stretch_press))
                self.offset=round(dx*ratio)
            if cmd in HANDLES:
                if e.type in ('MOUSEMOVE','X','Y','LEFT_CTRL','RIGHT_CTRL','LEFT_SHIFT','RIGHT_SHIFT') or release:
                    gesture=self.handle_drag
                    try:
                        gesture.precise=e.alt or (release and gesture.precise)
                        delta=dx,dy
                        # Letting go of the button first or of Shift first gives the same result.
                        gesture.snap=gesture.snapped if release else snap_step(e)
                        if e.ctrl:
                            gesture.mirror=True
                            self.mirror_free=None
                        elif gesture.mirrored:
                            # Ctrl often comes up just before the button. Only a
                            # further move means going on with one side.
                            if self.mirror_free is None:self.mirror_free=x,y
                            gesture.mirror=release or math.hypot(x-self.mirror_free[0],y-self.mirror_free[1])<6
                        moved=delta!=gesture.last or gesture.snap!=gesture.snapped or gesture.mirror!=gesture.mirrored
                        if moved:gesture.move(*delta)
                        if release:
                            if moved or gesture.changed:self.sync_handle()
                            else:self.redraw_views()
                            if gesture.changed:self.finish_graph_drag(gesture,'PotatoKey · 贝塞尔手柄')
                            self.reuse_page=True
                            self.handle_drag=None
                            self.drag=None
                        else:
                            if moved:self.sync_handle(True)
                            gesture.repaint=True
                    except (ReferenceError,RuntimeError,ValueError) as exc:
                        self.rollback()
                        self.drag=None
                        self.report({'WARNING'},str(exc))
                return run
            if cmd in ('graph_press','marquee','blank'):
                click=math.hypot(x-ox,y-oy)<3
                if cmd=='graph_press' and not click:
                    self.drag=('marquee',args[1]),ox,oy
                if e.type=='MOUSEMOVE':
                    if click:
                        self.box_preview=None
                        self.restore_box_objects(ctx)
                    else:
                        layers=self.box_layers(ctx,x,y)
                        keys,last=self.box_keys(x,y) if layers is None else ((),None)
                        same=self.mode and layers is None and keys==self.box_preview
                        self.box_preview=keys if layers is None else layers
                        rows=self.box_rows(y,keys) if layers is None and not self.mode else keys
                        if not same:self.preview_box_objects(ctx,layers,rows,last)
                if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                    self.box_preview=None
                    self.framing.implicit=None
                    layers=None if click else self.box_layers(ctx,x,y)
                    if click:self.restore_box_objects(ctx)
                    if layers is not None:
                        held=self.folder_picks if args[1]!='replace' else set()
                        self.apply_layer_selection(ctx,layers)
                        folders.pick(self,held-set(self.box_folders) if args[1]=='remove' else held|set(self.box_folders))
                    elif self.mode and click and cmd!='blank':
                        segment=self.nearest_segment(ox,oy)
                        if segment:
                            self.select_segment(ctx,segment,args[1])
                            self.fit_interval()
                        elif args[1]=='replace':
                            # Deselect the keys only. The layer and its curves stay.
                            self.marked.clear()
                            self.key_anchor=self.single_on_release=None
                    elif click and args[1]=='replace':
                        if not self.fold_expressions():self.clear_layer(ctx)
                    elif click and cmd=='blank':pass
                    else:
                        keys,last=self.box_keys(x,y)
                        if self.mode==2:self.speed_picks=self.box_speeds
                        rows=self.box_rows(y,keys) if not self.mode else []
                        changed=keys!=self.marked
                        if not changed and not last:self.restore_box_objects(ctx)
                        self.marked=keys
                        if rows:
                            self.layers.clear()
                            if last:self.activate_key(ctx,last,keep_rows=True)
                            else:
                                self.obj,path,axis=rows[-1]
                                self.focus(ctx,path,axis)
                                self.marked=keys
                            self.picked=rows
                            self.sync_key_objects(ctx,rows,self.obj)
                        elif last:self.activate_key(ctx,last,keep_rows=True)
                        elif (changed or not self.mode) and args[1] in ('remove','replace'):
                            self.retarget(ctx)
                        if self.mode and (last or changed):self.fit_interval()
                    self.box_original=None
                    self.drag=None
                return run
            if cmd=='key':
                if not graph_edit:
                    release=e.type=='LEFTMOUSE' and e.value=='RELEASE'
                    if e.type!='MOUSEMOVE' and not release:return run
                    dx,dy=x-ox,0.
                try:
                    if not self.key_drag and math.hypot(x-ox,y-oy)>=2:
                        drag_type=SpeedDrag if self.mode==2 and self.group_rates else KeyDrag
                        if self.stretch_press:drag_type=motion.Stretch
                        self.key_drag=drag_type(self,s,args,oy,ox)
                        self.point_snap=PointSnap(self,s,args,self.key_drag.origin,oy) if graph_edit and not self.stretch_press else None
                    gesture=self.key_drag
                    if gesture:
                        if graph_edit:
                            if isinstance(gesture,SpeedDrag):gesture.precise=motion_input.precise
                            if abs(dy)<2 and abs(dx)>4 and not motion_input.precise:dy=0
                        # Letting go of the button first or of Shift first gives the same result.
                        if self.point_snap:
                            self.point_snap.on=self.point_snap.on if release else e.shift
                            if self.point_snap.on:self.offset,dy,self.snap_target,self.snap_row=self.point_snap(dx,dy,ratio)
                        if self.point_snap and self.point_snap.on:pass
                        elif (not graph_edit and e.shift) or (graph_edit and e.ctrl and not self.point_toggle and motion_input.axis!='Y'):
                            target=gesture.origin+self.offset
                            nearest=min([s.frame_current]+[m.frame for m in s.timeline_markers],key=lambda t:abs(t-target))
                            if abs(nearest-target)<ratio*12:
                                self.offset=round(nearest-gesture.origin)
                                self.snap_target=nearest
                        selected=gesture.move(self.offset,dy)
                        if selected is not None:
                            self.marked=selected
                            if not release:self.sync_handle(True)
                        if not release and isinstance(gesture,(KeyDrag,SpeedDrag)):gesture.repaint=True
                    if release:
                        if gesture:
                            if selected is not None or gesture.changed:self.sync_handle()
                            else:self.redraw_views()
                        if gesture and gesture.changed:
                            if self.speed_picks and gesture.last[0]:self.speed_picks=self.shifted_picks(gesture.last[0],gesture)
                            self.finish_graph_drag(gesture,'PotatoKey · '+('等比例伸缩' if self.stretch_press else '拖动关键帧'))
                        elif self.point_toggle and not gesture and math.hypot(x-ox,y-oy)<2:
                            channels=animated(s.objects[args[1]])
                            targets=linked_keys(s,self.point_toggle,self.axes)
                            # Judge by an axis that moves, as the drawn icon does.
                            keys,j=channels[args[2]].keyframe_points,args[3]
                            if still(keys,j):
                                when=keys[j].co.x
                                for fc in channels:
                                    if (args[1],fc.data_path,fc.array_index,when) not in targets:continue
                                    n=next(n for n,k in enumerate(fc.keyframe_points) if k.co.x==when)
                                    if not still(fc.keyframe_points,n):
                                        keys,j=fc.keyframe_points,n
                                        break
                            # Diamond, hourglass, circle, diamond again.
                            action={'normal':'f9','ease':'point_auto','in':'point_auto','out':'point_auto'}.get(symbol(keys,j),'point_linear')
                            if 'FINISHED' in self.edit('multi_'+action,value=json.dumps(sorted(targets))):
                                self.redraw_views()
                        elif self.drop_on_release is not None and not gesture and math.hypot(x-ox,y-oy)<3:
                            self.marked=set(self.drop_on_release)
                            if self.marked:self.key_anchor=self.key_anchor if self.key_anchor in self.marked else min(self.marked)
                            self.retarget(ctx)
                        elif self.single_on_release and math.hypot(x-ox,y-oy)<3:
                            self.marked=self.single_on_release
                            self.activate_key(ctx,args,keep_rows=True)
                        if not gesture and self.drop_on_release is None and math.hypot(x-ox,y-oy)<2 and not (e.ctrl or e.shift or e.alt or e.oskey):
                            self.framing.implicit=None
                            ids=next((keys for _,_,keys,meta in self.dots if meta==args),None)
                            if ids and self.pending_link==args:
                                link=self.speed_link(ctx,args)
                                self.marked=set(ids)
                                self.activate_key(ctx,args,keep_rows=True)
                                self.drag=None
                                if link:self.command(ctx,link[1])
                                else:workflow.open_velocity(self,ctx,args)
                            elif ids:
                                self.last_graph_click=(time.monotonic(),x,y,self.mode,frozenset(ids))
                        self.pending_link=None
                        self.key_drag=None
                        self.drag=None
                except CHANNEL_ERRORS as exc:
                    self.rollback()
                    self.drag=None
                    self.drag_warning=(time.monotonic()+2.2,x,y,str(exc))
                    self.accent()
                    self.report({'WARNING'},language.native(str(exc)))
                return run
            strip=cmd in ('move','left','right')
            if strip and abs(x-ox)<2:self.offset=0
            if e.shift and strip and abs(x-ox)>=2:
                ob=s.objects.get(args[1])
                if ob:
                    origin=span(ob,s)[int(cmd=='right')]
                    target=origin+self.offset
                    nearest=min([s.frame_current]+[m.frame for m in s.timeline_markers],key=lambda t:abs(t-target))
                    if abs(nearest-target)<ratio*12:
                        self.offset=round(nearest-origin)
                        self.snap_target=nearest
            if strip and self.offset:
                # One shared delta keeps staggered edges intact. The shortest
                # layer stops the entire trim at one remaining frame.
                spans=[span(s.objects[n],s) for n in self.move_names]
                if self.strip_units:
                    edges=[folders.limits([span(s.objects[n],s) for n in g],cmd) for g in self.strip_units]
                    low,high=max(v for v,_ in edges),min(v for _,v in edges)
                else:
                    low=max(-1048573-a if cmd!='right' else a-b for a,b in spans)
                    high=min(1048573-b if cmd!='left' else b-a for a,b in spans)
                if not low<=self.offset<=high:
                    self.offset=max(low,min(high,self.offset))
                    self.snap_target=None
            if strip and self.offset and not self.live and (e.type=='MOUSEMOVE' or
                    (e.type=='LEFTMOUSE' and e.value=='RELEASE')):
                self.strip_click_only=False
                # Shift-drag snaps, Shift-click selects a range. Restore a group only
                # when there is a real frame displacement to preview or commit.
                if tuple(self.layers)!=self.move_names:
                    self.apply_layer_selection(ctx,list(self.move_names))
            if cmd=='value':
                # Small pointer tremors count as clicks, with no temporary scene writes.
                if not self.live and abs(x-ox)<2:
                    if e.type=='LEFTMOUSE' and e.value=='RELEASE':
                        self.drag=None
                        if self.shift_press:
                            self.choose_property(ctx,args[1],args[2],args[3] if (args[1],args[2]) in self.axes else -1,True)
                        else:
                            self.number_edit=NumberField(s.objects[args[1]],args[2],args[3],s.frame_current_final)
                            self.set_divider_cursor(False)
                    return run
                path,a=args[2:]
                # Integrate travel so pressing Shift mid-scrub never jumps.
                self.pending+=(x-self.scrub_x)*(.1 if e.shift else 1)*(.01 if path.endswith('location') else 1/factor(path,a))
                self.scrub_x=x
                if path=='color':self.pending=max(0,min(1,self.pending))
            if cmd in ('value','move','left','right') and e.type=='MOUSEMOVE':
                if not self.live and ((strip and not self.offset) or
                                      (cmd=='value' and self.shift_press and abs(x-ox)<2)):return run
                try:self.preview(ctx,args)
                except (ValueError,RuntimeError) as exc:
                    self.rollback()
                    self.drag=None
                    self.report({'WARNING'},str(exc))
                return run
            if cmd=='seek':self.seek(ctx,fr,e.shift)
            if cmd=='resize':self.H=y
            if e.value=='RELEASE' and e.type in ('LEFTMOUSE','MIDDLEMOUSE'):
                self.rollback()
                self.drag=None
                if strip:
                    if self.offset:
                        if self.strip_units:
                            plan={n:d for n,d in folders.shifted(self,s,cmd,self.offset).items() if d}
                            self.edit(cmd,value=json.dumps({'names':list(plan),'offsets':list(plan.values())}))
                        else:self.edit(cmd,delta=self.offset,value=json.dumps(self.move_names))
                    elif self.strip_click_only:
                        self.choose_strip(ctx,args)
                    self.move_names=()
                    return run
                if cmd=='value' and self.shift_press:
                    if abs(x-ox)<2:
                        axis=args[3] if (args[1],args[2]) in self.axes else -1
                        self.choose_property(ctx,args[1],args[2],axis,True)
                        return run
                    self.obj=args[1]
                    if self.obj not in self.layers:self.layers.clear()
                if cmd=='value' and math.isclose(self.pending,self.initial,rel_tol=0,abs_tol=1e-10):
                    self.pending=self.initial
                if cmd=='value' and self.pending!=self.initial:
                    split=(args[1],args[2]) in self.axes
                    self.edit('property',value=args[2],delta=args[3],x=self.pending,grouped=not split,relative=self.pending-self.initial)
                    self.focus(ctx,args[2],args[3] if split else -1)
            return run
        if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
            up=e.type=='WHEELUPMOUSE'
            # Same as After Effects: wheel = up / down, Shift = sideways,
            # Alt = time zoom at the pointer, Ctrl on curves = value zoom.
            graph=None
            if self.mode and x>=self.L:
                # Several notches can arrive before a redraw refreshes graph_range.
                lock=self.lock_height
                graph=lock if lock and lock[0]==self.mode else self.graph_range
            if e.alt:
                self.begin_navigation()
                pivot=fr if x>=self.L else ctx.scene.frame_current_final
                length=max(1 if self.mode else 6,min(200000,self.length*(.8 if up else 1.25)))
                self.left=pivot-(pivot-self.left)*length/self.length
                self.length=length
            elif e.shift:
                self.begin_navigation()
                self.left+=self.length*(-.1 if up else .1)
            elif x<self.L and (e.ctrl or self.hot==('row_height',)):
                self.adjust_layout(ctx,'row_height',self.row_height+(1 if up else -1))
            elif graph:
                self.begin_navigation()
                mode,low,high=graph
                if e.ctrl:
                    size=min(1e12,max(1e-7,(high-low)*(.8 if up else 1.25)))
                    ratio=(y-58)/max(1,self.H-RULER_HEIGHT-84)
                    low+=ratio*(high-low-size)
                    high=low+size
                else:
                    step=(high-low)*(.1 if up else -.1)
                    low,high=low+step,high+step
                if high>low:self.lock_height=mode,low,high
            else:
                self.begin_navigation(rows_only=True)
                self.scroll=max(0,min(self.layer_count-self.page_count,self.scroll+(-3 if up else 3)))
            return run
        if e.type=='F' and e.ctrl and e.value=='PRESS':
            self.begin_search()
            return run
        if e.type in ('LEFTMOUSE','RIGHTMOUSE') and e.value in ('PRESS','DOUBLE_CLICK'):
            previous=self.layout_click
            self.layout_click=None
            control=self.pick_at(x,y)
            if control and control[0]=='blur_all':
                if e.type=='RIGHTMOUSE':self.blur_menu(ctx)
                else:self.blur_control(ctx,'toggle')
                return run
            if control and control[0] in ('clock','search','clear',*_column_fields,'row_height','columns','fold_all','shy_all'):
                self.last_name_click=('',0.,0.,0.)
                op=control[0]
                if e.type=='RIGHTMOUSE':
                    if op not in ('search','clear'):self.layout_menu(ctx)
                elif op=='clock':
                    self.time_frames=bool(layout_setting(ctx.preferences,'time_frames',not self.time_frames))
                    self.area.tag_redraw()
                elif op=='search':self.begin_search()
                elif op=='clear':
                    self.search=''
                    self.scroll=0
                elif op=='shy_all':self.toggle_shy(ctx)
                elif op=='fold_all':
                    names=self.filtered_layers
                    if self.opened & (self.listed if self.folder_open else names):
                        self.opened.difference_update(names)
                        self.pinned.clear()
                        if self.mode:self.clear_curves()
                    elif any(uid!=self.home or not on for uid,on in self.folder_open.items()):folders.fold_all(self,ctx,not self.unfolded)
                    else:
                        self.opened.update(names)
                        for n in names:self.filt.pop(n,None)
                    self.scroll=0
                elif op in _column_fields:
                    if e.value=='DOUBLE_CLICK' or (previous and previous[0]==op and
                            time.monotonic()-previous[1]<ctx.preferences.inputs.mouse_double_click_time*.001 and
                            math.hypot(x-previous[2],y-previous[3])<4):
                        setattr(self,op,layout_setting(ctx.preferences,op,_layout_defaults[op]))
                        self.area.tag_redraw()
                    else:
                        self.column_origin=self.cols,{k:getattr(self,k) for k in ('panel_width',*_column_fields)}
                        self.drag=(op,getattr(self,op),self.cols.current[op]),x,y
                elif op=='row_height':self.drag=(op,self.row_height,self.row_height),x,y
                return run
        if e.type in ('LEFTMOUSE','RIGHTMOUSE') and e.value in ('PRESS','DOUBLE_CLICK'):
            row=next((uid for low,high,uid in self.folder_rows if low<=y<high),None) if x<self.L or not self.mode else None
            if row is not None and e.type=='RIGHTMOUSE':
                folders.menu(self,ctx,row)
                return run
            args=self.pick_at(x,y) if e.type=='LEFTMOUSE' and (x<self.L or row is not None) else None
            if row is not None and x<self.L or args and args[0] in ('folder_fold','folder_strip','folder_left','folder_right'):
                self.pending_link=None
                if not args or args[0].startswith('folder'):
                    if not args:pass
                    elif args[0] in ('folder_strip','folder_left','folder_right'):
                        self.last_name_click=('',0.,0.,0.)
                        folders.grab(self,ctx,{'folder_strip':'move','folder_left':'left','folder_right':'right'}[args[0]],e,args[1],x,y)
                    elif args[0]=='folder_eye' and (row:=folders.find(ctx,args[1])) and row.layer.exclude:folders.press(self,ctx,e,args,x,y)
                    elif args[0] in ('folder_eye','folder_lock','folder_shy') or args[0]=='folder_solo' and not e.alt and ctx.mode=='OBJECT':
                        self.drag=('switch',workflow.SwitchStroke(self,ctx,args[0][7:],args[1],y)),x,y
                    else:folders.press(self,ctx,e,args,x,y)
                    self.area.tag_redraw()
                    return run
        if e.type=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK'):
            hit=next((a for i,j,w,h,a in reversed(self.hit) if i<=x<i+w and j<=y<j+h),None)
            self.pending_link=None
            if previous_click and not (e.shift or e.ctrl or e.alt or e.oskey):
                when,px,py,mode,prior=previous_click
                target=self.pick_at(x,y)
                if (mode==self.mode and target and target[0]=='key' and math.hypot(x-px,y-py)<5 and
                        (e.value=='DOUBLE_CLICK' or time.monotonic()-when<ctx.preferences.inputs.mouse_double_click_time*.001)):
                    ids=next((keys for _,_,keys,meta in self.dots if meta==target),None)
                    # A quick second press can still turn into a drag.
                    if ids and prior==ids:self.pending_link=target
            prev,stamp,xx,yy=self.last_name_click
            self.last_name_click=('',0.,0.,0.)
            if hit and hit[0] in ('group','property_space','channel','channel_detail') and not (e.shift or e.ctrl or e.alt or e.oskey):
                row=(hit[1],hit[2],hit[3] if len(hit)>3 else -1)
                now=time.monotonic()
                if e.value=='DOUBLE_CLICK' or (prev==row and math.hypot(x-xx,y-yy)<5 and
                        now-stamp<ctx.preferences.inputs.mouse_double_click_time*.001):
                    self.choose_property(ctx,*row,False)
                    self.marked=self.keys_in_rows(s,[row])
                    self.area.tag_redraw()
                    return run
                self.last_name_click=(row,now,x,y)
            if not (e.shift or e.ctrl) and hit and ((hit[0]=='select' and hit[2]==-1 and x>=self.cols.name-4)
                    or (hit[0]=='move' and comps.is_layer(s.objects.get(hit[1])))):
                now=time.monotonic()
                if e.value=='DOUBLE_CLICK' or (prev==hit[1] and now-stamp<ctx.preferences.inputs.mouse_double_click_time*.001 and math.hypot(x-xx,y-yy)<5):
                    # On a composition the written name renames, the rest of its row opens it.
                    near,far=self.name_spans.get(hit[1],(0,0))
                    named=hit[0]=='select' and near<=x<=far
                    if not (e.alt or named) and comps.source(s.objects.get(hit[1])):
                        self.obj=hit[1]
                        return self.command(ctx,'comp:open')
                    self.begin_name(s.objects[hit[1]])
                    return run
                self.last_name_click=(hit[1],now,x,y)
        if e.value!='PRESS' and not (e.type=='LEFTMOUSE' and e.value=='DOUBLE_CLICK' and (self.pending_link or e.shift or e.ctrl or (hit and hit[0] in ('key_button','insert','channel_key','channel_value','eye','lock','shy','blur','expand','transform','extra','section','fx_open','fx_more','fx_toggle','fx_bool','fx_text','solo','solo_clear','move','left','right')))):
            return pas if e.type not in ('LEFTMOUSE','RIGHTMOUSE') else run
        op=''
        if (self.mode and x>=self.L and y<self.bounds[3] and e.type=='G'
                and not (e.ctrl or e.alt or e.oskey or e.shift)):
            visible=[p for p in self.dots if p[2] & self.marked and
                     (self.mode!=2 or (side:=self.speed_side(p[3],p[1])) is None
                      or any(self.speed_picks.get(ident,side)==side for ident in p[2]))]
            if not visible or e.is_repeat:return run
            px,py,_,meta=min(visible,key=lambda p:(x-p[0])**2+(y-p[1])**2)
            drag_type=SpeedDrag if self.mode==2 and self.group_rates else KeyDrag
            try:
                self.key_drag=drag_type(self,s,meta,py,px)
                self.point_snap=PointSnap(self,s,meta,self.key_drag.origin,py)
            except (ValueError,IndexError,RuntimeError) as exc:
                self.report({'WARNING'},str(exc))
                return run
            self.drag=meta,x,y
            self.graph_motion=GraphMotion(x,y,grab=True)
            self.ghost=[]
            self.single_on_release=self.point_toggle=self.drop_on_release=None
            self.stretch_press=False
            self.offset=0
            self.snap_target=None
            return run
        if e.type=='MIDDLEMOUSE':
            self.begin_navigation(rows_only=not e.ctrl and x<self.L)
            if self.mode and x>=self.L and y<self.bounds[3] and self.graph_range:
                self.drag=('graph_pan',self.left,self.length,self.graph_range,self.lock_height,e.ctrl),x,y
                return run
            if e.ctrl:
                # Over the ruler of a graph there are no rows to stretch.
                self.drag=('zoom',self.left,self.length,self.scroll,self.row_height,x>=self.L,not self.mode or x<self.L),x,y
                return run
            self.drag=('pan',self.left,self.scroll,x>=self.L),x,y
            return run
        if e.type=='RIGHTMOUSE':
            target=self.pick_at(x,y)
            if target and target[0].startswith('fx_') or target and target[0]=='channel_value' and target[2].startswith('~'):
                path=target[2].lstrip('~')
                effects.menu(self,ctx,target[1],path,target[0] not in ('fx_open','fx_toggle','fx_more'))
                return run
            if target and target[0] in ('expr','channel','channel_value','channel_key','channel_detail'):
                token=fx.row(target)
                self.set_divider_cursor(False)
                self.open_menu(lambda menu,context:fx.menu(menu.layout,token))
                return run
            if target and target[0]=='key':
                ids=next((ids for _,_,ids,meta in self.dots if meta==target),None)
                if not ids:return run
                if not ids & self.marked:
                    self.marked=set(ids)
                    self.activate_key(ctx,target,keep_rows=True)
                selection=sorted(self.marked)
                link=self.speed_link(ctx,target)
                def key_menu(menu,context):
                    if link:
                        enabled,cmd=link
                        title='连续速度（出速跟随入速）' if self.mode==2 else '连续手柄（对齐切线）'
                        menu.layout.operator('pm.command',text=title,
                                             icon='CHECKBOX_HLT' if enabled else 'CHECKBOX_DEHLT').cmd=cmd
                        menu.layout.separator()
                    workflow.key_options(menu.layout,target)
                    part_menu(menu.layout)
                    clipboard_menu(menu.layout)
                    menu.layout.operator('pm.command',text='删除关键帧    Backspace',icon='TRASH').cmd='delete:'+json.dumps(selection)
                self.set_divider_cursor(False)
                self.open_menu(key_menu)
                return run
        if e.type=='RIGHTMOUSE' and self.mode and x>=self.L and y<self.bounds[3]:
            uneven=self.uneven_rows(s)
            def graph_menu(menu,context):
                def option(op,title,checked=None):
                    icon='NONE' if checked is None else 'CHECKBOX_HLT' if checked else 'CHECKBOX_DEHLT'
                    menu.layout.operator('pm.command',text=title,icon=icon).cmd=op
                option('mode1','数值曲线     2',self.mode==1)
                option('mode2','速度曲线     3',self.mode==2)
                if self.mode==2 and uneven:option('even_axes','统一各轴缓动')
                menu.layout.separator()
                option('height','自动适配高度',not self.lock_height)
                option('tips','悬停显示曲线数值',self.graph_tips)
                option('fitkeys','适配所选关键帧     F' if self.marked else '适配     F')
                option('mode0','返回时间轴     1')
                menu.layout.separator()
                self.graph_options(menu.layout,context_menu=True)
                menu.layout.separator()
                option('comp:settings','合成设置…    Ctrl K')
            self.set_divider_cursor(False)
            self.open_menu(graph_menu)
            return run
        if e.type=='RIGHTMOUSE' and (x<self.L or not self.mode):
            layer=next((a[1] for _,j,_,h,a in self.hit if a[0]=='select' and a[2]==-1 and j<=y<j+h),None)
            if layer:
                self.layer_menu(ctx,layer,x,y)
                return run
            row=next((a for i,j,w,h,a in reversed(self.hit) if a[0]=='group' and j<=y<j+h),None)
            if row:
                arg=self.pick_at(x,y)
                name,path=row[1:3]
                split=can_split(path) and (name,path) in self.axes
                axis=row[3] if split else (arg[3] if arg and arg[0]=='value' else 0)
                here=self.row_keys(s,name,path,axis if split else -1)
                def draw(menu,context):
                    fx.menu(menu.layout,(name,path,axis if split or (arg and arg[0]=='value') else -1))
                    def item(op,label,icon):
                        menu.layout.operator('pm.command',text=label,icon=icon).cmd=json.dumps([op,name,path,axis])
                    if can_split(path):
                        item('join' if split else 'split','合并维度' if split else '分离维度',
                             'LINKED' if split else 'UNLINKED')
                        menu.layout.separator()
                    item('add','添加关键帧','KEY_HLT')
                    if here:
                        menu.layout.operator('pm.command',text='删除当前帧关键帧',icon='TRASH').cmd='delete:'+json.dumps(here)
                self.set_divider_cursor(False)
                self.open_menu(draw)
                return run
        # Consume unused context clicks only inside the running overlay.
        # Outside this region the modal handler already returned PASS_THROUGH.
        if e.type=='RIGHTMOUSE':
            if (not self.pick_at(x,y) and x<self.far and 0<=y<self.bounds[3]
                    and (not self.mode or x<self.L)):
                self.set_divider_cursor(False)
                self.open_menu(comps.blank_menu)
            return run
        if e.type=='LEFTMOUSE':
            args=self.pick_at(x,y)
            if not args:
                l,b,r,t=self.bounds
                if l<=x<r and b<=y<t:
                    # Delay marquee preview in the graph so the selected
                    # points stay lit until a blank click is released.
                    self.box_preview=None
                    intent='graph_press' if self.mode else 'marquee'
                    layer_track=not self.mode and (not any(lo<=y<hi for lo,hi,_ in self.layer_rows)
                        or any(a[0]=='select' and a[2]==-1 and j<=y<j+h for _,j,_,h,a in self.hit))
                    self.drag=(intent,'remove' if e.ctrl else 'add' if e.shift else 'replace',layer_track),x,y
                    self.offset=0
                elif x<l and b<=y<t:
                    self.box_preview=None
                    self.drag=('blank','remove' if e.ctrl else 'add' if e.shift else 'replace'),x,y
                return run
            op=args[0]
            if op=='expr_fold' or e.alt and op in ('insert','channel_key'):
                if any(ed.error for ed in closing):return run
                muted=None
                if op!='expr_fold':
                    try:muted=fx.toggle_enabled(ctx,args[1:])
                    except CHANNEL_ERRORS as exc:
                        self.report({'WARNING'},str(exc))
                        return run
                if muted or (closing and muted is None):
                    for ed in closing:
                        if ed.token in self.editors:self.fold_editor(ed)
                    self.area.tag_redraw()
                elif muted is False and closing:
                    for ed in closing:ed.muted=False
                else:
                    bpy.ops.pm.expression('INVOKE_DEFAULT',token=json.dumps(args[1:]))
                    if op=='expr_fold' and self.editor:self.editor.focus=False
                return run
            if op=='expr' or (e.alt and op in ('value','channel_value')):
                self.drag=('expr',*args[1:]),x,y
                return run
            if op in ('value','channel_value','key_button','insert','channel_key'):
                obj=s.objects.get(args[1])
                if obj:
                    path,i=args[2:]
                    if path.startswith('~'):source,raw,idx=obj,path[1:],i
                    elif path.startswith('@'):
                        try:source,raw,idx=fx.endpoint(s,args[1:])[0]
                        except (ValueError,TypeError,IndexError,AttributeError):return run
                    else:source,raw,idx=obj,path,i
                    if fx.blocked(source,raw,idx):
                        self.drag=('expr_menu',*args[1:]),x,y
                        return run
            if op.startswith('fx_'):
                effects.press(self,ctx,args,e)
                self.area.tag_redraw()
                return run
            if op in ('default_key','tint','dash'):
                if op in ('tint','dash'):self.drag=args,x,y
                else:self.layer_edit('default_key',args[1],value=args[2])
                return run
            if op=='solo_clear':
                self.end_solo()
                return run
            if op=='blur_unavailable' or op=='blur' and s.render.engine!='CYCLES':
                self.say('逐层运动模糊仅适用于 Cycles')
                return run
            if op=='blur' and not workflow.blur_editable(s.objects.get(args[1])):
                self.say('请先解锁图层或独立化链接对象')
                return run
            if op in ('eye','lock','shy','solo','blur'):
                if op=='solo' and e.alt:self.toggle_solo(ctx,args[1],True)
                elif op=='solo' and ctx.mode!='OBJECT':self.report({'INFO'},'请在物体模式切换独显')
                else:self.drag=('switch',workflow.SwitchStroke(self,ctx,op,args[1],y)),x,y
                return run
            self.shift_press=e.shift
            if op=='section':
                sections={(n,*args[2:]) for n in self.targets(ctx,args[1])}
                if args[1:] in self.sections_closed:self.sections_closed.difference_update(sections)
                else:self.sections_closed.update(sections)
                self.area.tag_redraw()
                return run
            if op in ('value','channel_value') and e.ctrl:
                _,name,path,axis=args
                self.choose_property(ctx,name,path,axis if op=='channel_value' or (name,path) in self.axes else -1,
                                     e.shift,toggle=True)
                return run
            if op=='channel_value':
                _,name,path,axis=args
                try:self.adjustment=ChannelBatch(self,ctx,s.objects[name],path,axis)
                except CHANNEL_ERRORS as exc:
                    self.report({'WARNING'},str(exc))
                    return run
                if not e.shift:
                    self.obj=name
                    if name not in self.layers:self.layers.clear()
                    self.focus(ctx,path,axis)
                self.scrub_x=x
                self.drag=args,x,y
                return run
            if op in ('channel','channel_detail'):
                self.choose_property(ctx,*args[1:],e.shift,select_keys=True,toggle=e.ctrl)
                return run
            if op in ('channel_key','channel_seek'):
                _,name,path,axis=args[:4]
                self.obj=name
                self.layers.clear()
                self.focus(ctx,path,axis)
                if self.idx<0:return run
                fc=animated(s.objects[name])[self.idx]
                now=s.frame_current+s.frame_subframe
                if op=='channel_seek':
                    direction=args[-1]
                    times=(k.co.x for k in fc.keyframe_points if direction*(k.co.x-now)>.0001)
                    target=(min if direction>0 else max)(times,default=None)
                    if target is not None:s.frame_set(math.floor(target),subframe=target-math.floor(target))
                else:
                    here=[(name,path,axis,k.co.x) for k in fc.keyframe_points if abs(k.co.x-now)<.0001]
                    if here and not adding_on_blur:self.delete_keys(ctx,here)
                    elif not here:self.edit('channel_insert',value=path,delta=axis)
                self.focus(ctx,path,axis)
                self.redraw_views()
                return run
            if op in ('transform','extra'):
                toggles=self.transform_closed if op=='transform' else self.extra
                names=self.targets(ctx,args[1])
                if args[1] in toggles:toggles.difference_update(names)
                else:toggles.update(names)
                if self.mode and self.obj in names and self.prop:
                    if op=='transform' and args[1] in toggles or op=='extra' and self.prop.startswith('delta_') and args[1] not in toggles:
                        self.clear_curves()
                self.area.tag_redraw()
                return run
            if op=='scale_link':
                self.layer_edit(op,args[1],value=args[2])
                return run
            if op in ('key_button','insert'):
                try:guard(s.objects[args[1]])
                except ValueError as exc:
                    self.report({'WARNING'},str(exc))
                    return run
                self.sweep_moved=adding_on_blur
                self.drag=('sweep',s.frame_current+s.frame_subframe,{args[1:]:None}),x,y
                return run
            if op in ('work_in','work_out','work_move'):
                self.work_preview=args[1:]
                self.drag=args,x,y
                return run
            if op in ('join','split'):
                self.dimension_command(ctx,json.dumps([op,args[1],args[2],0]))
                return run
            if op in ('group','property_space'):
                self.choose_property(ctx,args[1],args[2],args[3] if len(args)>3 else -1,e.shift,select_keys=op=='group',toggle=e.ctrl)
                return run
            if op=='select' and args[2]==-1:
                group=len(self.layers)>1 and args[1] in self.layers and not (e.shift or e.ctrl)
                # With a whole folder selected, a row inside it is grabbed on its own.
                if group and any(args[1] in f.names() for f in folders.chosen(self,ctx)):group=False
                if not group:self.choose_layer(ctx,args[1],e.shift,e.ctrl)
                if not (e.shift or e.ctrl) and not s.objects[args[1]].pm_lock:
                    self.drop_line=None
                    self.drag=('stack',args[1],group),x,y
                return run
            if op in ('move','left','right'):
                # Keep the group lit while grabbing a selected strip. A plain
                # click on a different strip still selects it on mouse down.
                name=args[1]
                self.move_names=self.strip_group(s,name)
                self.strip_click_only=len(self.move_names)>1 and not (e.shift or e.ctrl)
                if not self.strip_click_only:self.choose_layer(ctx,name,e.shift,e.ctrl)
                self.drag=args,x,y
                self.offset=0
                self.snap_target=None
                return run
            if op=='value':self.scrub_x=x
            if op=='matte_link':
                self.drag=args,x,y
                return run
            if op=='matte_field':
                matte.picker(self,ctx,matte.targets(self,ctx,args[1]))
                return run
            if op=='matte_mode':
                self.open_menu(lambda menu,context:matte.options(menu.layout,self,context,s.objects[args[1]]))
                return run
            if op=='value' and e.shift:
                self.initial=self.pending=getattr(s.objects[args[1]],args[2])[args[3]]
                self.drag=args,x,y
                return run
            if op=='label':
                self.label_targets=self.targets(ctx,args[1])
            if op in HANDLES:
                # A tangent belongs to its own channel, even on a non-active curve.
                _,slot,name,ci=args
                self.obj,self.idx=name,ci
                fc=animated(s.objects[name])[ci]
                self.prop=fc.data_path
                self.axis=-1 if vector_property(s.objects[name],self.prop,self.axes) else fc.array_index
            if op not in HANDLES and op not in ('seek','expand','extra','key','label','link','parent_field'):
                if op!='value' or args[1] not in self.layers:self.layers.clear()
                self.picked.clear()
            self.snap_target=None
            self.ghost=[]
            if op=='select':self.accent()
            if self.mode and (op=='key' or op in HANDLES):
                # Snapshot rendered coordinates only. Never keep Keyframe RNA
                # across fc.update(), and never add a hit target to the ghost.
                if op=='key':
                    self.ghost=[pts for trace in self.graph_cache.traces if trace.row[0]==args[1]
                                for pts,name,ci,j in trace.paths()
                                if (j>=0 and ci==args[2] and args[3] in (j,j+1))
                                or (j<0 and any(self.marked & keys for keys in self.group_segments[name,ci,j]))]
                else:
                    self.ghost=[pts for trace in self.graph_cache.traces if trace.row==(self.obj,self.idx)
                                for pts,name,ci,j in trace.paths() if j==args[1]]
            if op in ('label','parent_field'):
                self.popup=op,args[1],x,y
                self.pop_hits=[]
                self.pop_scroll=0
                return run
            if op=='link':
                self.drag=args,x,y
                return run
            if op in HANDLES:
                try:
                    bundle=self.group_handles.get(args[:2])
                    self.handle_drag=make_grip(self,s,args)
                    self.mirror_free=None
                    if e.ctrl:
                        self.handle_drag.mirror=True
                        self.handle_drag.move(0.,0.)
                        self.sync_handle()
                except CHANNEL_ERRORS as exc:
                    if self.handle_drag:self.rollback()
                    self.report({'WARNING'},str(exc))
                    return run
                if not bundle:self.key=args[1]
            elif op not in ('key','ease','mode0','mode1','mode2','seek'):
                self.graph_scope.clear()
                self.marked.clear()
            if op in ('expand','value','earlier','later'):
                self.obj=args[1]
                self.marked.clear()
                if op=='expand':
                    self.clear_curves()
                    names=self.targets(ctx,self.obj)
                    for n in names:self.filt.pop(n,None)
                    if self.obj in self.opened:self.opened.difference_update(names)
                    else:self.opened.update(names)
                    if self.obj in self.opened:
                        slots=1 if self.obj in self.transform_closed else 5
                        self.scroll+=max(0,slots-int((y-self.bounds[1])/self.row_height))
                    return run
                path=args[2]
                a=args[3] if len(args)>3 else -1
                self.focus(ctx,path,a if (self.obj,path) in self.axes else -1)
                if op in ('earlier','later'):
                    direction=1 if op=='later' else -1
                    now=s.frame_current+s.frame_subframe
                    frames=(p.co.x for fc in animated(s.objects[self.obj]) if fc.data_path==path
                            and (a<0 or fc.array_index==a) and (path!='color' or fc.array_index==3)
                            for p in fc.keyframe_points if direction*(p.co.x-now)>.0001)
                    target=(min if direction>0 else max)(frames,default=None)
                    if target is not None:
                        s.frame_set(math.floor(target),subframe=target-math.floor(target))
                        self.focus(ctx,path,a)
                if op=='value':
                    if self.mode==1 and (self.obj,path) not in self.axes:
                        self.value_axes[self.obj,path]=a
                    self.initial=self.pending=getattr(s.objects[self.obj],path)[a]
                    self.drag=args,x,y
                return run
            if op in ('select','key'):
                if self.obj!=args[1]:
                    self.obj=args[1]
                    self.idx=self.key=0
                    self.prop=None
                if op=='select':
                    ob=ctx.view_layer.objects.get(self.obj)
                    if ob and ob.visible_get() and ctx.mode=='OBJECT':
                        if not e.shift:
                            for v in list(ctx.selected_objects):v.select_set(False)
                        ob.select_set(True)
                        ctx.view_layer.objects.active=ob
                    if args[2]>=0:self.idx=args[2];self.key=0;self.prop=None;self.axis=-1
                    return run
                if op=='key':
                    ids=next((ids for _,_,ids,meta in self.dots if meta==args),set())
                    if not ids:return run
                    if self.mode==2:
                        side=self.speed_side(args,y)
                        for ident in ids:
                            if side is None:self.speed_picks.pop(ident,None)
                            else:self.speed_picks[ident]=side
                    self.press_range=(self.low,self.low+(self.H-RULER_HEIGHT-84)/self.scale) if self.mode else None
                    if self.mode==1 and not self.fitted():
                        self.value_view=(self.graph_scope.copy(),self.left,self.length,self.low,
                                         self.low+(self.H-RULER_HEIGHT-84)/self.scale)
                    self.single_on_release=self.drop_on_release=None
                    rectangle=self.timeline_range(s,ids) if e.shift else None
                    self.stretch_press=e.alt and not (e.ctrl or e.oskey)
                    # On a selected key the whole selection changes together.
                    self.point_toggle=(set(self.marked) if ids<=self.marked else set(ids)) if (e.ctrl or e.oskey) and not (e.shift or e.alt) else None
                    if self.point_toggle:
                        self.marked=set(self.point_toggle)
                    elif e.shift and not (e.ctrl or e.oskey) and ids<=self.marked:
                        # A drag moves the whole selection. Only a click changes it.
                        self.drop_on_release=rectangle or self.marked-ids
                    elif rectangle:
                        self.marked=self.marked|rectangle if e.ctrl else rectangle
                    elif (e.ctrl or e.shift) and ids<=self.marked:
                        self.marked.difference_update(ids)
                        self.retarget(ctx)
                        return run
                    elif e.shift or e.ctrl:self.marked.update(ids)
                    elif not (ids & self.marked):self.marked=set(ids)
                    else:
                        self.marked.update(ids)
                        self.single_on_release=set(ids)
                    if not e.shift or self.key_anchor not in self.marked:
                        self.key_anchor=min(ids)
                    self.activate_key(ctx,args,keep_rows=bool(self.mode) or e.shift or e.ctrl or bool(self.single_on_release))
                    self.range_anchor=(self.obj,self.prop,self.axis)
            if op in ('key','seek','resize','out','in','speedout','speedin'):
                if self.mode and (op=='key' or op in HANDLES):
                    self.graph_motion=GraphMotion(x,y)
                self.drag=args,x,y
                self.offset=0
                if op=='seek':
                    self.seek_drag=SeekPreview()
                    self.seek(ctx,fr,e.shift)
                return run
        elif (e.ctrl or e.oskey) and not (e.shift or e.alt) and e.type in ('X','C','V'):
            if e.is_repeat or self.tag_selection:return run
            layers=self.layers and not (self.marked or self.picked or self.prop)
            if e.type=='V' and workflow.paste_artwork(self,ctx):return run
            if e.type=='V' and workflow.clip_kind=='layers':
                self.command(ctx,'layers_paste')
            elif e.type in ('X','C') and layers:
                self.command(ctx,'layers_cut' if e.type=='X' else 'layers_copy')
            elif e.type!='X':self.clipboard_keys(ctx,'keys_copy' if e.type=='C' else 'keys_paste')
            return run
        elif e.type in ('BACK_SPACE','DEL') and not (e.ctrl or e.alt or e.shift or e.oskey):
            if e.is_repeat:return run
            if self.marked:self.delete_keys(ctx,self.marked)
            elif (self.layers or self.folder_picks) and not self.picked and not self.prop:self.delete_layers(ctx)
            return run
        elif (e.ctrl or e.oskey) and not e.alt and e.type in ('LEFT_BRACKET','RIGHT_BRACKET'):
            if not self.mode and not self.picked and not self.marked:
                up=e.type=='RIGHT_BRACKET'
                self.arrange(ctx,('top' if up else 'bottom') if e.shift else ('up' if up else 'down'))
            return run
        elif e.type=='ESC':return run
        elif e.ctrl and e.alt and e.type=='B':op='range'
        elif e.ctrl and e.type=='Z':
            self.loosen_height()
            self.marked.clear()
            self.undone=True
            return pas
        elif e.type=='F2' or (e.type=='A' and e.ctrl and e.shift):
            self.clear_layer(ctx)
            return run
        elif e.type=='A' and e.ctrl and not e.alt:
            if not self.mode and not (self.marked or self.picked):
                self.apply_layer_selection(ctx,[n for n in self.filtered_layers if not s.objects[n].pm_lock])
                folders.pick_lit(self,ctx)
                return run
            self.speed_picks.clear()
            self.marked={key for _,_,ids,_ in self.dots for key in ids}
            if self.dots:self.activate_key(ctx,self.dots[-1][3],keep_rows=True)
            return run
        elif e.type in ('LEFT_ARROW','RIGHT_ARROW') and not e.oskey:
            if e.alt and not e.ctrl:
                self.nudge_keys(ctx,(1 if e.type=='RIGHT_ARROW' else -1)*(10 if e.shift else 1))
                return run
            op='plus' if e.type=='RIGHT_ARROW' else 'minus'
        elif e.ctrl and not (e.shift and e.type=='F9'):return pas
        elif e.type in ('EQUAL','MINUS','NUMPAD_PLUS','NUMPAD_MINUS') and not e.alt:
            self.begin_navigation()
            zoom_in=e.type in ('EQUAL','NUMPAD_PLUS')
            t=s.frame_current+s.frame_subframe
            at=(t-self.left)/self.length
            if not 0<=at<=1:at=.5
            self.length=min(200000,max(1 if self.mode else 6,self.length*(.67 if zoom_in else 1/.67)))
            self.left=t-at*self.length
            return run
        elif e.type in ('ONE','TWO','THREE') and not (e.alt or e.shift):
            op={'ONE':'mode0','TWO':'mode1','THREE':'mode2'}[e.type]
        elif e.type=='F' and not e.alt:op='fitkeys'
        elif e.type=='SLASH' and e.shift:
            self.open_menu(shortcut_help,title='PotatoKey · 快捷键')
            return run
        elif e.type in PROP:
            if not e.alt or e.shift:self.shortcut_properties(ctx,e)
            return run
        elif e.type in ('LEFT_BRACKET','RIGHT_BRACKET','I','O'):
            o=s.objects.get(self.obj)
            if o:self.layer_timing(s,o,e.type in ('LEFT_BRACKET','I'),e.type in ('I','O'),e.alt)
            return run
        else:
            op={'SPACE':'play','F9':'ease','F3':'graph' if e.shift else '', 'B':'B','N':'N','NUMPAD_ASTERIX':'marker','EIGHT':'marker' if e.shift else '','U':'show','J':'prev','K':'next','HOME':'fit','PAGE_UP':'minus','PAGE_DOWN':'plus'}.get(e.type,'')
        return self.command(ctx,op,(),e)
    def open_side_dialog(self,ctx,name,event,cmd):
        # Blender anchors operator dialogs at the window pointer.
        scale=ctx.preferences.system.ui_scale
        x=min(self.win.width-155*scale,self.reg.x+self.pad+self.L*self.unit+162*scale)
        y=min(self.win.height-135*scale,max(145*scale,event.mouse_y))
        initial=event.mouse_x,event.mouse_y
        self.win.cursor_warp(round(x),round(y))
        try:getattr(bpy.ops.pm,cmd)('INVOKE_DEFAULT',layer=name)
        finally:self.win.cursor_warp(*initial)

    def command(self,ctx,op,args=(),e=None):
        self.play_preview=self.zoom_preview=self.zoom_seed=None
        s=ctx.scene
        pas={'PASS_THROUGH'}
        run={'RUNNING_MODAL'}
        self.area.tag_redraw()
        if op in ('smart_fit','graph_options','graph_solo','batch_grips','join_keys','free_keys','toggle_join') or op.startswith('fill:'):
            if self.mode:self.graph_option(ctx,op)
            return run
        reason=interaction.unavailable(self,ctx,op)
        if reason:
            self.say(reason)
            return run
        if op.startswith('blur:'):
            self.blur_control(ctx,op[5:])
            return run
        if op=='anchor_view':
            anchors.begin(self,ctx)
            return run
        if op=='toggle_wave':
            self.show_wave=not self.show_wave
            timeline_media.clear()
            return run
        if op in ('layers_cut','layers_copy','layers_paste'):
            try:workflow.layer_clipboard(self,ctx,op)
            except (RuntimeError,ValueError,OSError,TypeError,KeyError,AttributeError) as exc:
                self.report({'WARNING'},str(exc))
            return run
        if op=='delete_markers':
            self.delete_markers(ctx)
            return run
        if op.startswith('remove_slider:'):
            name,key=json.loads(op.split(':',1)[1])
            self.layer_edit('remove_slider',name,value=key)
            return run
        if op.startswith('mode') or op=='graph':self.tag_selection=None
        if op in ('duplicate','velocity') or op.startswith(('velocity:','align:')):
            workflow.command(self,ctx,op)
            return run
        if op.startswith('comp:'):
            comps.command(self,ctx,op[5:])
            return run
        if op.startswith('folder:'):
            folders.command(self,ctx,op[7:])
            return run
        if op=='effects':
            # The press on the lit button closed the search. Its release must not open the menu.
            if not self.search_closed:effect_menu.show(self,ctx)
            self.search_closed=False
            return run
        if op.startswith('fxadd:'):
            effect_menu.choose(self,ctx,op[6:])
            return run
        if op.startswith('window:'):
            toolbox.toggle(self,ctx,op[7:])
            return run
        if op.startswith('fx:'):
            effects.command(self,ctx,op[3:])
            return run
        if op.startswith('fxset:'):
            name,path,value=json.loads(op[6:])
            row=effects.locate(s.objects[name],path)
            if row.kind=='data':value=(s.objects if row.prop.fixed_type.identifier=='Object' else getattr(bpy.data,effects.IDS[row.prop.fixed_type.identifier])).get(value)
            try:effects.assign(self,ctx,name,path,0,value)
            except (ValueError,RuntimeError,TypeError) as exc:self.say(str(exc))
            return run
        if op.startswith('curve:'):
            self.toolbox.command(self,ctx,op[6:])
            return run
        if op.startswith('layer:'):
            self.layer_command(ctx,op[6:])
            return run
        if op.startswith('matte:'):
            matte.command(self,ctx,*json.loads(op[6:]))
            return run
        if op.startswith('tag:'):
            action,names,frame=json.loads(op[4:])
            show=lambda:bpy.ops.pm.layer_tag('INVOKE_DEFAULT',targets=json.dumps(names),frame=frame,action=action)
            if action=='remove':show()
            else:
                # Beside the marker, not with its OK under the click that opened it.
                x=self.L+(frame-self.left)/self.length*(self.R-self.L)
                x=max(self.L,min(self.R,x))
                self.open_at(x+175 if x+330<self.R else x-175,self.mouse[1],show)
            return run
        if op in ('marker','marker_name'):
            self.add_marker(ctx) if op=='marker' else self.name_marker(ctx)
            return run
        if op in ('layers_menu','keys_menu'):
            self.open_menu(PM_MT_layers.draw if op=='layers_menu' else PM_MT_keys.draw,position=(getattr(self,'mouse',(220,0))[0],self.H))
            return run
        if op.startswith('snippet:'):
            if self.editor:
                self.editor.replace(op[8:])
                self.editor.reveal=True
            return run
        if op.startswith('preset:'):
            if self.editor:
                self.editor.anchor,self.editor.pos=0,len(self.editor.text)
                self.editor.replace(fx.PRESETS[int(op[7:])][2])
                self.editor.reveal=True
            return run
        if op in ('fit','fitkeys','graph','mode0','mode1','mode2','late_peak'):
            keep=self.mode and self.fitted() and op in ('mode1','mode2')
            if op!='late_peak' or not self.fitted():self.speed_view=self.value_view=None
            # The same keys stay framed on the other graph.
            if keep and op=='mode2':self.speed_view=(self.graph_scope.copy(),self.left,self.length,1.,'fit')
            elif keep:self.value_view=(self.graph_scope.copy(),self.left,self.length,0.,1.,'fit')
        if op in ('controller','controller:each','split_layer','time_reverse','pivot') or op.startswith('pivot:'):
            motion.command(self,ctx,op)
            return run
        if op in ('copy_curve','paste_curve','copy_value','paste_value'):
            self.clipboard_part(ctx,op)
            return run
        if op in ('keys_copy','keys_paste','keys_replace','keys_offset'):
            self.clipboard_keys(ctx,op)
            return run
        if op=='solo_clear':
            self.end_solo()
            return run
        if op=='tips':
            self.graph_tips=not self.graph_tips
            self.tip_due=0.
            return run
        if op=='height':
            self.lock_height=None if self.lock_height else getattr(self,'graph_range',None)
            self.height_fixed=bool(self.lock_height)
            self.value_view=self.speed_view=None
            return run
        if op in ('fit','fitkeys','graph','mode0','mode1','mode2'):
            self.lock_height=None
            self.framing=graph_view.Framing()
            if op=='mode0' or op=='graph' and self.mode:self.graph_solo=None
        if op.startswith('continuity:'):
            name,*params=json.loads(op.split(':',1)[1])
            self.layer_edit('continuous',name,value=json.dumps(params))
            self.loosen_height()
            return run
        if op=='even_axes':
            rows=self.uneven_rows(s)
            if rows:self.layer_edit('even_axes',rows[0][0],value=json.dumps(rows))
            self.loosen_height()
            return run
        if op.startswith('delete:'):
            self.delete_keys(ctx,{tuple(key) for key in json.loads(op[7:])})
            return run
        if op.startswith('['):
            self.dimension_command(ctx,op)
            return run
        if op=='shortcuts':
            self.open_menu(shortcut_help,title='PotatoKey · 快捷键')
            return run
        if op=='merge_axes':
            self.axes.clear()
            self.picked.clear()
            self.graph_scope.clear()
            if self.prop:self.focus(ctx,self.prop)
            return run
        if op=='full_lights':
            self.full_lights=not self.full_lights
            for name in list(self.filt):
                ob=s.objects.get(name)
                if ob and ob.type=='LIGHT' and self.filt[name]!='U':self.filt.pop(name)
            return run
        if op in ('plus','minus','prev','next'):self.pause_playback()
        if op=='play':bpy.ops.screen.animation_play()
        elif op=='reset_work':
            self.edit('work_bounds',value=json.dumps(workarea.comp(s)))
        elif op=='work':
            s.use_preview_range=not s.use_preview_range
            workarea.sync(s)
            bpy.ops.ed.undo_push(message='启用预览范围' if s.use_preview_range else '停用预览范围')
        elif op=='range' and (folder:=folders.active(self,ctx)):
            self.edit('work_bounds',value=json.dumps(folders.bounds(self,ctx,folder)))
        elif op=='shy_all':self.toggle_shy(ctx)
        elif op=='only':self.only=not self.only;self.scroll=0
        elif op=='show':
            if not e or not e.is_repeat:self.toggle_animated(ctx)
        elif op=='fit':self.zoom(s)
        elif op=='search':self.begin_search()
        elif op=='layout':self.layout_menu(ctx)
        elif op.startswith('height:'):self.adjust_layout(ctx,'row_height',int(op[7:]))
        elif op.startswith('pitch:'):
            self.value_pitch=layout_setting(ctx.preferences,'value_pitch',int(op[6:]))
        elif op=='toggle_frames':
            self.time_frames=bool(layout_setting(ctx.preferences,'time_frames',not self.time_frames))
        elif op=='toggle_auto_open':
            layout_setting(ctx.preferences,'auto_open',not bool(layout_setting(ctx.preferences,'auto_open')))
        elif op=='layout_reset':
            for key in _layout_fields:
                setattr(self,key,layout_setting(ctx.preferences,key,_layout_defaults[key]))
        elif op=='collapse':
            self.opened.clear()
            if self.mode:self.clear_curves()
            self.scroll=0
        elif op.startswith('mode'):
            if not self.mode or op=='mode0':
                self.graph_scope.clear()
                self.graph_pool=[]
            self.mode=int(op[-1])
            if self.mode:self.lastmode=self.mode
            else:self.marked=linked_keys(s,self.marked,self.axes)
        elif op=='graph':
            self.graph_scope.clear()
            self.graph_pool=[]
            self.mode=0 if self.mode else self.lastmode
            if not self.mode:self.marked=linked_keys(s,self.marked,self.axes)
        elif op=='fitkeys':self.fit_keys(s)
        elif op in ('stagger','parent'):bpy.ops.pm.dialog('INVOKE_DEFAULT',cmd=op,name_id=self.obj)
        elif op in ('back','forward'):self.key+=1 if op=='forward' else -1
        elif op in ('plus','minus'):s.frame_set(s.frame_current+(1 if op=='plus' else -1)*(10 if e.shift else 1))
        elif op in ('prev','next'):
            now=s.frame_current+s.frame_subframe
            direction=1 if op=='next' else -1
            times={m.frame for m in s.timeline_markers}
            for name in self.layers or [self.obj]:
                ob=s.objects.get(name)
                if ob:
                    times.update(k.co.x for fc in animated(ob) for k in fc.keyframe_points)
            dest=min((t for t in times if (t-now)*direction>.0001),key=lambda t:abs(t-now),default=None)
            if dest is not None:
                s.frame_set(math.floor(dest),subframe=dest-math.floor(dest))
                if not self.left<=dest<=self.left+self.length:self.left=dest-.5*self.length
        elif op=='late_peak':
            obj=s.objects.get(self.obj)
            channels=animated(obj) if obj else []
            if 0<=self.idx<len(channels) and 0<=self.key<len(channels[self.idx].keyframe_points)-1:
                self.edit('late_peak')
                self.redraw_views()
            else:self.report({'INFO'},'请先选中一段曲线')
        elif op in ('ease','slow','fast'):
            a,b={'ease':(.333,.333),'slow':(.7,.15),'fast':(.15,.7)}[op]
            if op=='ease' and self.marked:
                action=('fout' if e.ctrl else 'fin') if e and e.shift and e.type=='F9' else 'f9'
                selected=linked_keys(s,self.marked,self.axes)
                self.edit('multi_'+action,value=json.dumps(sorted(selected)))
            else:self.edit('ease',x=a,y=b)
        elif op:self.edit(op)
        else:return pas
        return run

def shortcut_help(menu,context):
    for group,entries in (
        ('播放',(
            ('播放 / 停止', 'Space'),
            ('暂停播放', '左键单击时间线'),
            ('跳到入点 / 出点', 'I / O'),
            ('预览范围起点 / 终点', 'B / N'),
            ('预览所选图层范围', 'Ctrl Alt B'),
            ('添加或编辑标记', 'Shift 8   ·   小键盘 *'),
            ('上一帧 / 下一帧', 'PageUp / PageDown'),
            ('移动播放头', '← →   ·   加 Shift 移 10 帧'),
            ('上一个 / 下一个关键帧或标记', 'J / K'),
            ('吸附播放头 / 精细调整数值', 'Shift 拖动'),
        )),
        ('关键帧',(
            ('缓入', 'Shift F9'),
            ('缓出', 'Ctrl Shift F9'),
            ('插入属性关键帧', 'Alt Shift + P R S T'),
            ('关键帧速度', '双击时间轴关键帧'),
            ('匀速 → 缓动 → 平滑经过', 'Ctrl 点击关键帧'),
            ('复制 / 粘贴关键帧', 'Ctrl C / Ctrl V'),
            ('只复制 / 粘贴缓动曲线', 'Ctrl Alt C / Ctrl Alt V'),
            ('只复制 / 粘贴数值', 'Alt C / Alt V'),
            ('贴到别的图层', '选中目标图层再粘贴，多层按列表顺序对应'),
            ('偏移粘贴', 'Ctrl Shift V'),
            ('等比例伸缩选中帧', 'Alt 拖动首帧或尾帧'),
            ('关键帧时间反转', 'Ctrl Alt R'),
            ('移动选中帧', 'Alt ← →   ·   加 Shift 移 10 帧'),
            ('切换曲线连续性', '双击中间关键帧'),
            ('曲线移动 / 限制方向', 'G / X 或 Y'),
            ('曲线点吸附：水平、垂直、别的点、刻度', 'Shift 拖动'),
            ('曲线点精调 / 只吸附时间', '拖动中按 Alt / Ctrl'),
            ('手柄吸附水平、垂直和角度', 'Shift 每 5°'),
            ('这一段两头的手柄一起动', 'Ctrl 拖动或点一下手柄'),
            ('手柄精调', 'Alt 拖动'),
            ('缓动 / 删除', 'F9 / Backspace'),
        )),
        ('图层',(
            ('快捷搜索效果', 'Shift Space  或  /'),
            ('曲线库', 'C'),
            ('对齐', 'D'),
            ('展开 / 收起右侧栏', 'Shift N'),
            ('新建空对象并绑定', 'Ctrl Alt Shift Y'),
            ('移动入点 / 出点到播放头', '[ / ]'),
            ('取消选择', 'Ctrl Shift A / F2'),
            ('独显图层 / 仅此层', '点击圆点 / Alt 点击'),
            ('清除独显', '点击表头圆点'),
            ('独显属性 / 叠加显示', 'P R S T / 加 Shift'),
            ('新建合成 / 合成设置', 'Ctrl N / Ctrl K'),
            ('预合成所选图层', 'Ctrl Shift C'),
            ('编入新分组 / 移出分组', 'Ctrl G / Ctrl Shift G'),
            ('改变图层所在分组', '拖动图层到分组上或分组外'),
            ('移动整组 / 改整组长度', '拖动分组条身 / 两端'),
            ('合成范围裁到工作区', 'Ctrl Shift X'),
            ('进入合成 / 重命名', '双击图标或时间条 / 双击名字'),
            ('展开 / 收起动画属性', 'U  ·  未选图层时作用于全部'),
            ('已修改 / 表达式 / 所选属性', 'UU / EE / SS'),
            ('效果属性', 'E'),
            ('剪切图层', 'Ctrl X'),
            ('复制图层', 'Ctrl C'),
            ('粘贴图层', 'Ctrl V'),
            ('原位复制图层', 'Ctrl D'),
            ('连续选择 / 逐项选择图层', 'Shift 点击 / Ctrl 点击'),
            ('全选图层或当前关键帧 / 取消选择', 'Ctrl A / F2'),
            ('移动多层 / 同步修剪', '框选后拖动条身 / 两端'),
            ('修剪选中层到播放头', 'Alt [ / Alt ]'),
            ('图层上移 / 下移', 'Ctrl ] / Ctrl ['),
            ('图层置顶 / 置底', 'Ctrl Shift ] / Ctrl Shift ['),
            ('删除标记、关键帧或图层', 'Backspace / Del'),
            ('分割图层', 'Ctrl Shift D'),
            ('创建居中锚点', 'Ctrl Alt Home'),
        )),
        ('视图',(
            ('逐级取消（关闭请点 PotatoKey）', 'Esc'),
            ('快捷键', 'Shift /'),
            ('数值列位置 / 数值间距', '拖动分隔线 / 右键表头'),
            ('搜索图层 / 调整行距', 'Ctrl F / 左栏 Ctrl 滚轮'),
            ('上下翻图层 / 左右移动时间', '滚轮 / Shift 滚轮'),
            ('以鼠标为中心缩放时间', 'Alt 滚轮'),
            ('上下左右拖动画面', '按住中键'),
            ('左右拉时间长短 / 上下拉行高', '按住 Ctrl 中键'),
            ('曲线上下移动 / 纵向缩放', '滚轮 / Ctrl 滚轮'),
            ('时间轴 / 数值 / 速度', '1 / 2 / 3'),
            ('切换曲线编辑器', 'Shift F3'),
            ('层级 / 最近关联的合成', 'Tab / Shift Esc'),
            ('上一场景 / 下一场景', 'Shift , / Shift .'),
            ('曲线平移 / 缩放', '中键 / Ctrl 中键'),
            ('适配选区 / 全部时间', 'F / Home'),
            ('以播放头为中心缩放', '+ / −'),
        )),
    ):
        section=menu.layout.submenu(group)
        for title,keys in entries:
            row=section.split(factor=.5,align=True)
            row.label(text=title)
            row.label(text=keys)

class PM_Command(bpy.types.Operator):
    bl_idname='pm.command'
    bl_label='PotatoKey'
    bl_options={'INTERNAL'}
    cmd:StringProperty()
    @classmethod
    def description(cls,ctx,properties):
        return language.native('加到所有选中的图层' if properties.cmd.startswith('fxadd:') else interaction.DESCRIPTIONS.get(properties.cmd,cls.bl_label))
    def invoke(self,ctx,event):
        # From one of Blender's menus the timeline has not seen where the mouse went.
        if runner:
            runner.mouse_at=event.mouse_x,event.mouse_y
            # Blender invokes header buttons with the WINDOW region as context.
            if (event.type=='LEFTMOUSE' and self.cmd!='play' and ctx.window==runner.win
                    and ctx.area==runner.area and any(
                        g.type=='HEADER' and g.x<=event.mouse_x<g.x+g.width and g.y<=event.mouse_y<g.y+g.height
                        for g in ctx.area.regions)):
                runner.pause_playback()
        return self.execute(ctx)
    def execute(self,ctx):
        if runner and not runner.drag:
            view=runner
            try:
                view.command(ctx,self.cmd)
                view.failures.pop('command',None)
            except Exception:
                view.recover(ctx,'command')
                return {'CANCELLED'}
            return {'FINISHED'}
        return {'CANCELLED'}

def marker_label(scene):
    return ('编辑' if any(m.frame==scene.frame_current for m in scene.timeline_markers) else '添加')+'标记…    Shift 8'

def submenu(layout,label):
    # Native Blender menu callbacks can also be invoked through wm.call_menu.
    return layout.submenu(label) if hasattr(layout,'submenu') else layout

class PM_MT_layers(bpy.types.Menu):
    bl_label='图层'
    def draw(self,ctx):
        root=self.layout
        for cmd,label in (('layers_cut','剪切图层    Ctrl X'),('layers_copy','复制图层    Ctrl C'),
                          ('layers_paste','粘贴图层    Ctrl V'),('duplicate','原位复制图层    Ctrl D'),
                          ('split_layer','分割图层    Ctrl Shift D'),('comp:pack','预合成所选图层…    Ctrl Shift C')):
            root.operator('pm.command',text=label).cmd=cmd
        root.separator()
        root.operator('pm.command',text='添加效果…').cmd='effects'
        for key,label in (('align','对齐…    D'),('stagger','错帧…'),('nulls','空对象…')):root.operator('pm.command',text=label).cmd='window:'+key
        tools=submenu(root,'变换与排列')
        for cmd,label in (('controller','新建控制空对象    Ctrl Alt Shift Y'),('anchor_view','三维锚点    Y'),
                          ('parent','设置父级'),('merge_axes','合并全部维度')):
            tools.operator('pm.command',text=label).cmd=cmd
        display=submenu(root,'图层显示')
        for cmd,label,flag in (('only','仅动画图层','only'),('shy_all','隐藏害羞图层','hide_shy'),
                               ('full_lights','显示灯光全部变换','full_lights')):
            icon='CHECKBOX_HLT' if getattr(runner,flag,False) else 'CHECKBOX_DEHLT'
            display.operator('pm.command',text=label,icon=icon).cmd=cmd
        display.operator('pm.command',text='清除图层独显').cmd='solo_clear'
        display.operator('pm.command',text='收起全部').cmd='collapse'
        timing=submenu(root,'时间与标记')
        timing.operator('pm.command',text=marker_label(ctx.scene)).cmd='marker'
        timing.operator('pm.command',text='停用预览范围' if ctx.scene.use_preview_range else '启用预览范围').cmd='work'
        timing.operator('pm.command',text='显示全部时间    Home').cmd='fit'
        timing.operator('pm.command',text='适配    F').cmd='fitkeys'
        root.separator()
        root.operator('pm.command',text='行距和列宽',icon='ALIGN_JUSTIFY').cmd='layout'
        root.operator('pm.command',text='快捷键    Shift /',icon='KEYINGSET').cmd='shortcuts'

def part_menu(layout):
    for kind,title,mod in (('curve','缓动曲线','Ctrl Alt'),('value','数值','Alt')):
        layout.operator('pm.command',text=f'只复制{title}    {mod} C').cmd='copy_'+kind
        paste=layout.column(align=True)
        paste.enabled=kind in motion.parts
        paste.operator('pm.command',text=f'只粘贴{title}    {mod} V').cmd='paste_'+kind
    layout.separator()


def clipboard_menu(layout,more=None):
    label='复制关键帧'
    if runner and not runner.marked:
        if runner.picked:label='复制选中属性的关键帧'
        elif runner.layers:label='复制所选图层的关键帧'
    layout.operator('pm.command',text=label+('' if runner and runner.layers else '    Ctrl C'),icon='COPYDOWN').cmd='keys_copy'
    paste=layout.column(align=True)
    paste.enabled=bool(key_clipboard)
    count=len({row[0] for row in key_clipboard})
    label=f'粘贴关键帧（{count} 层）' if count>1 else '粘贴到播放头'
    paste.operator('pm.command',text=label+('' if workflow.clip_kind=='layers' else '    Ctrl V'),icon='PASTEDOWN').cmd='keys_paste'
    if more is not None:paste=more
    paste.operator('pm.command',text='偏移粘贴    Ctrl Shift V').cmd='keys_offset'
    layout.operator('pm.command',text='关键帧时间反转    Ctrl Alt R').cmd='time_reverse'
    layout.separator()

class PM_MT_keys(bpy.types.Menu):
    bl_label='关键帧'
    def draw(self,ctx):
        root=self.layout
        root.operator('pm.command',text='曲线库…    C').cmd='window:curves'
        root.operator('pm.command',text='关键帧速度…').cmd='velocity'
        for cmd,label in (('ease','缓动    F9'),('linear','线性'),('hold','保持')):
            root.operator('pm.command',text=label).cmd=cmd
        more=MenuRows() if hasattr(root,'submenu') else root
        clipboard_menu(root,more)
        workflow.alignment_options(submenu(root,'对齐与分布'))
        dest=submenu(root,'更多复制与粘贴')
        if dest!=root:dest.items.extend(more.items)
        part_menu(dest)
        curves=submenu(root,'曲线与缓动')
        for cmd,label in (('back','上一段'),('forward','下一段'),('late_peak','末端单峰'),
                          ('fast','快出'),('slow','慢出'),('bounce','弹跳'),('elastic','弹性'),
                          ('reverse','反转缓动'),('batch','批量粘贴')):
            curves.operator('pm.command',text=label).cmd=cmd

from . import expressions as fx
from . import compositions as comps
from . import folders
from . import motion_tools as motion
from . import anchors
from . import matte
from . import workflow
from . import native_ui,interaction,effects,text_ui,effect_menu,toolbox,console
from .inline import Editor,MENUS,MenuRows,Popup,ref_text,menu_surface

_timeline_original=None

def header_width(ctx):
    return ctx.area.width/max(.5,ctx.preferences.system.ui_scale)

def timeline_controls(self,ctx):
    # Dispatch only the native callback. Other add-ons keep their own entries.
    if not (runner and ctx.area==runner.area and ctx.window==runner.win
            and ctx.area.ui_type=='TIMELINE' and ctx.space_data==runner.space):
        return _timeline_original(self,ctx)
    layout=self.layout
    scene=ctx.scene
    settings=scene.tool_settings
    def caption(label):
        if language.current(ctx)=='SPUD':return dict(text='',icon_value=language.potato_icon())
        return dict(text=language.native(label),translate=False)
    width=header_width(ctx)
    if width<1150:
        layout.menu('PM_MT_marker',text='',icon='MARKER')
        layout.popover(panel='PM_PT_playback',text='',icon='PREFERENCES')
    else:
        layout.menu('PM_MT_marker',**caption('标记'))
        layout.popover(panel='PM_PT_playback',**caption('播放'))
    layout.separator_spacer()
    key=layout.row(align=True)
    key.prop(settings,'use_keyframe_insert_auto',text='',toggle=True)
    key.popover(panel='PM_PT_keyframing',text='',icon='KEYTYPE_'+settings.keyframe_type+'_VEC')
    transport=layout.row(align=True)
    transport.operator('screen.frame_jump',text='',icon='REW').end=False
    transport.operator('screen.time_jump',text='',icon='FRAME_PREV').backward=True
    transport.operator('screen.keyframe_jump',text='',icon='PREV_KEYFRAME').next=False
    if ctx.screen.is_animation_playing:
        transport.operator('screen.animation_pause',text='',icon='PAUSE')
    else:
        if scene.sync_mode!='AUDIO_SYNC' or ctx.preferences.system.audio_device!='JACK':
            transport.operator('screen.animation_play',text='',icon='PLAY_REVERSE').reverse=True
        transport.operator('screen.animation_play',text='',icon='PLAY')
    transport.operator('screen.keyframe_jump',text='',icon='NEXT_KEYFRAME').next=True
    transport.operator('screen.time_jump',text='',icon='FRAME_NEXT').backward=False
    transport.operator('screen.frame_jump',text='',icon='FF').end=True
    transport.popover(panel='PM_PT_playback_options',text='')
    layout.separator_spacer()
    frame=layout.row()
    frame.scale_x=1.15 if scene.show_subframe else .95
    frame.prop(scene,'frame_float' if scene.show_subframe else 'frame_current',text='')
    if width<1330:
        layout.popover(panel='PM_PT_frame_range',text='',icon='PREVIEW_RANGE')
        return
    limits=layout.row(align=True)
    limits.prop(scene,'use_preview_range',text='',toggle=True)
    fields=limits.row(align=True)
    fields.scale_x=.8
    prefix='frame_preview_' if scene.use_preview_range else 'frame_'
    fields.prop(scene,prefix+'start',**caption('开始'))
    fields.prop(scene,prefix+'end',**caption('结束'))


def timeline_hook(enable):
    global _timeline_original
    callbacks=getattr(bpy.types.DOPESHEET_HT_header.draw,'_draw_funcs',())
    if enable:
        if timeline_controls in callbacks:return
        for i,fn in enumerate(callbacks):
            if fn.__module__=='bl_ui.space_dopesheet' and fn.__qualname__=='DOPESHEET_HT_header.draw':
                _timeline_original=fn
                callbacks[i]=timeline_controls
                break
    elif timeline_controls in callbacks:
        callbacks[callbacks.index(timeline_controls)]=_timeline_original
        _timeline_original=None


def header(self,ctx):
    if ctx.area.ui_type!='TIMELINE':return
    active=runner and runner.area==ctx.area
    locale=language.current(ctx)
    def button(layout,label,cmd=None,icon='NONE',**options):
        if locale=='SPUD':
            options['icon_value']=language.potato_icon()
            label=''
        else:
            options['icon']=icon
            if locale=='EN':label=language.english(label)
        op=layout.operator('pm.view' if cmd is None else 'pm.command',text=label,translate=False,**options)
        if cmd is not None:op.cmd=cmd
    width=header_width(ctx)
    compact=active and width<1150
    button(self.layout,'' if active and width<795 else 'PotatoKey',icon='GRAPH',depress=bool(active))
    if updates.available and not updates.pending and not updates.job:
        self.layout.operator('pm.release',text='' if active and width<1150 else updates.tr('更新','Update'),translate=False,icon='IMPORT').apply=True
    if active:
        if runner.comp_has_parent:button(self.layout,'' if compact else '返回上级','comp:back','BACK')
        button(self.layout,'' if compact else '合成','comp:menu','SCENE_DATA',emboss=False)
        button(self.layout,'图层','layers_menu',emboss=False)
        button(self.layout,'关键帧','keys_menu',emboss=False)
        row=self.layout.row(align=True)
        for i,(name,icon) in enumerate((('时间轴','TIME'),('数值','IPO_BEZIER'),('速度','IPO_EASE_IN_OUT'))):
            button(row,'' if width<(965 if locale=='EN' else 900) else name,'mode'+str(i),icon,depress=runner.mode==i)
        if runner.mode in (1,2):
            tools=self.layout.row(align=True)
            button(tools,'' if compact else '适配','fitkeys','ZOOM_ALL')
            button(tools,'' if width<900 else '智能适配','smart_fit','FULLSCREEN_ENTER',depress=runner.smart_enabled())
            button(tools,'','graph_options','DOWNARROW_HLT')
        shelf=self.layout.row(align=True)
        pages={w.key for w in runner.toolbox.windows}
        button(shelf,'' if width<1300 else '效果','effects','SHADERFX',depress=console.searching(runner))
        for key,label,icon in (('curves','曲线库','NORMALIZE_FCURVES'),('align','对齐','ALIGN_CENTER'),('stagger','错帧','ALIGN_JUSTIFY'),('nulls','空对象','EMPTY_AXIS')):
            button(shelf,'' if width<1450 else label,'window:'+key,icon,depress=key in pages)
        path_menu=self.layout.row()
        path_menu.ui_units_x=2.0 if compact else {'ZH':4.5,'EN':5.9,'SPUD':2.0}[locale]
        if locale=='SPUD':path_menu.menu('PM_MT_spatial',text='',icon_value=language.potato_icon())
        else:path_menu.menu('PM_MT_spatial',translate=False,text='' if compact else language.native('空间路径'),icon='CURVE_BEZCURVE')

_playheads={}
_choice=None

@bpy.app.handlers.persistent
def playhead_before_undo(*_):
    global _choice
    _choice=None
    # Blender saves the current frame with every step. An editor's undo takes
    # back the edit and leaves the playhead where the user is looking.
    _playheads.clear()
    if runner:
        for s in bpy.data.scenes:_playheads[s.session_uid]=s.frame_current,s.frame_subframe,s.render.fps,s.render.fps_base
        # The same goes for the layers and properties being worked on.
        if runner.win in list(bpy.context.window_manager.windows):
            with bpy.context.temp_override(window=runner.win):_choice=runner.choice_before_undo(bpy.context)

@bpy.app.handlers.persistent
def playhead_after_undo(*_):
    global _choice
    choice,_choice=_choice,None
    rows=_playheads.copy()
    _playheads.clear()
    for s in {w.scene for w in bpy.context.window_manager.windows}:
        frame,part,*rate=rows.get(s.session_uid,(None,0.))
        # Taking back a new frame rate moves every key, so the old frame fits again.
        if frame is None or rate!=[s.render.fps,s.render.fps_base]:continue
        if (s.frame_current,s.frame_subframe)!=(frame,part):s.frame_set(frame,subframe=part)
    if choice and runner and runner.win in list(bpy.context.window_manager.windows):
        with bpy.context.temp_override(window=runner.win):runner.choice_after_undo(bpy.context,choice)

@bpy.app.handlers.persistent
def solo_before_save(*_):
    # Local view is part of Blender's saved screen layout. Only serialize
    # the user's original view, including any pre-existing local membership.
    view=runner
    if view and view.solo and not view.solo_resume:
        view.solo_resume=(view.solo_context,view.solo.copy())
        view.end_solo()

@bpy.app.handlers.persistent
def solo_after_save(*_):
    view=runner
    if not view or not view.solo_resume:return
    context,chosen=view.solo_resume
    view.solo_resume=None
    if view.area not in list(view.win.screen.areas):return
    with bpy.context.temp_override(window=view.win):
        ctx=bpy.context
        if context==(ctx.scene.session_uid,ctx.view_layer.name):
            view.apply_solo(ctx,chosen)

def _auto_open_timer():
    if runner:return None
    wm=getattr(bpy.context,'window_manager',None)
    if not wm or not layout_setting(bpy.context.preferences,'auto_open'):return None
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type=='DOPESHEET_EDITOR' and area.ui_type=='TIMELINE':
                reg=next((r for r in area.regions if r.type=='WINDOW'),None)
                if reg:
                    try:
                        with bpy.context.temp_override(window=win,area=area,region=reg):
                            bpy.ops.pm.view('INVOKE_DEFAULT')
                    except Exception:pass
                    return None
    return None

@bpy.app.handlers.persistent
def on_load(_):
    timeline_media.clear()
    console.stop(True)
    if runner:runner.stop()
    _view_cache.clear()

@bpy.app.handlers.persistent
def on_load_post(_):
    if layout_setting(bpy.context.preferences,'auto_open') and not bpy.app.timers.is_registered(_auto_open_timer):
        bpy.app.timers.register(_auto_open_timer,first_interval=.2)

def register():
    global font
    bpy.app.handlers.load_pre.append(on_load)
    bpy.app.handlers.load_post.append(on_load_post)
    bpy.app.handlers.save_pre.append(solo_before_save)
    bpy.app.handlers.save_post.append(solo_after_save)
    bpy.app.handlers.save_post_fail.append(solo_after_save)
    for handlers in (bpy.app.handlers.undo_pre,bpy.app.handlers.redo_pre):handlers.append(playhead_before_undo)
    for handlers in (bpy.app.handlers.undo_post,bpy.app.handlers.redo_post):handlers.append(playhead_after_undo)
    core_register()
    for cls in (*MENUS,workflow.PM_VelocityRow,workflow.PM_Velocity,fx.PM_OT_add_effect,fx.PM_OT_expression,comps.PM_Composition,PM_Preferences,PM_View,PM_Command,PM_MT_layers,PM_MT_keys):bpy.utils.register_class(cls)
    language.register()
    native_ui.register()
    spatial.register()
    path_keys.register()
    folders.register()
    effects.register()
    text_ui.register()
    effect_menu.register()
    console.register()
    bpy.types.DOPESHEET_HT_header.prepend(header)
    timeline_hook(True)
    updates.register()
    font=0

def unregister():
    updates.unregister()
    console.unregister()
    effect_menu.unregister()
    text_ui.unregister()
    effects.unregister()
    if bpy.app.timers.is_registered(toolbox.step):bpy.app.timers.unregister(toolbox.step)
    folders.unregister()
    path_keys.unregister()
    spatial.unregister()
    timeline_media.clear()
    if bpy.app.timers.is_registered(comps.sync_opacity):bpy.app.timers.unregister(comps.sync_opacity)
    if bpy.app.timers.is_registered(_auto_open_timer):bpy.app.timers.unregister(_auto_open_timer)
    for handlers,callback in ((bpy.app.handlers.load_pre,on_load),
                              (bpy.app.handlers.load_post,on_load_post),
                              (bpy.app.handlers.save_pre,solo_before_save),
                              (bpy.app.handlers.save_post,solo_after_save),
                              (bpy.app.handlers.save_post_fail,solo_after_save),
                              (bpy.app.handlers.undo_pre,playhead_before_undo),
                              (bpy.app.handlers.redo_pre,playhead_before_undo),
                              (bpy.app.handlers.undo_post,playhead_after_undo),
                              (bpy.app.handlers.redo_post,playhead_after_undo)):
        if callback in handlers:handlers.remove(callback)
    if runner:runner.stop()
    timeline_hook(False)
    bpy.types.DOPESHEET_HT_header.remove(header)
    native_ui.unregister()
    language.unregister()
    for cls in (PM_MT_keys,PM_MT_layers,PM_Command,PM_View,PM_Preferences,PM_Dialog,PM_Edit,comps.PM_Composition,fx.PM_OT_expression,fx.PM_OT_add_effect,workflow.PM_Velocity,workflow.PM_VelocityRow,*reversed(MENUS)):bpy.utils.unregister_class(cls)
    for name in ('pm_lock','pm_shy','pm_span','pm_in','pm_out','pm_label','pm_tags',*SCALE_LINKS.values()):delattr(bpy.types.Object,name)
    del bpy.types.Collection.pm_tags
    native_text.unregister()
    for cls in (PM_OT_layer_tag,PM_PT_marker_name,PM_LayerTag,defaults.PM_Tint,defaults.PM_Dash,timeline_media.PM_Follow):bpy.utils.unregister_class(cls)

