"""Align layers in camera or world space, stagger them in time, bind them to a null."""
import json
import math
import random
from contextlib import ExitStack
import bpy
import numpy as np
from mathutils import Vector
from . import motion_tools as mt, spatial
from .language import native

VIEWS={'WORLD':((1,0,0),(0,1,0),(0,0,1)),
       'XZ':((1,0,0),(0,0,1),(0,1,0)),'XY':((1,0,0),(0,1,0),(0,0,-1)),'YZ':((0,1,0),(0,0,1),(-1,0,0))}

# Every row acts on one basis vector. In the shot the third vector points
# away from the camera. In world space the basis is always positive XYZ.
SHOT_ROWS=(('left','hmid','right','hspread'),('bottom','vmid','top','vspread'),('front','dmid','back','dspread'))
WORLD_ROWS=tuple(tuple(a+s for s in ('low','mid','high','spread')) for a in 'xyz')
ALIGNMENT={op:((i,),kind) for rows in (SHOT_ROWS,WORLD_ROWS) for i,row in enumerate(rows)
           for op,kind in zip(row,('low','mid','high','spread'))}
ALIGNMENT.update(middle=((0,1),'mid'),xyzmid=((0,1,2),'mid'))

def reference(op,target):
    """Gaps refer to the selection. A picture has no near or far boundary."""
    axes,mode=ALIGNMENT[op]
    return 'SELECTION' if mode=='spread' or (target=='PICTURE' and axes==(2,)) else target


def points(ob,graph):
    """World positions of what the layer really shows, effects included."""
    ev=ob.evaluated_get(graph)
    if ob.type in ('MESH','CURVE','FONT','SURFACE','META'):
        mesh=None
        try:
            mesh=ev.to_mesh()
            n=len(mesh.vertices) if mesh else 0
            if 0<n<=300000:
                co=np.empty(n*3,np.float32)
                mesh.vertices.foreach_get('co',co)
                m=np.array(ev.matrix_world,dtype=np.float64)
                return co.reshape(-1,3)@m[:3,:3].T+m[:3,3]
        except RuntimeError:pass
        finally:
            if mesh:ev.to_mesh_clear()
    samples=[tuple(p) for p in mt.corners(ob,ev.matrix_world)]
    return np.array(samples or [tuple(ev.matrix_world.translation)],dtype=np.float64)


class Frame:
    """Directions to align along. In a perspective camera, distances shrink with depth."""
    def __init__(self,scene,view):
        self.camera=scene.camera if view=='CAMERA' else None
        self.perspective=False
        if view=='CAMERA':
            if not self.camera:raise ValueError('场景里还没有活动摄像机')
            cam=self.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
            self.lens=cam.data
            m=cam.matrix_world
            rot=m.to_3x3().normalized()
            self.right,self.up,self.depth=rot.col[0].copy(),rot.col[1].copy(),-rot.col[2]
            self.origin=m.translation.copy()
            self.perspective=self.lens.type!='ORTHO'
        else:
            self.right,self.up,self.depth=(Vector(v) for v in VIEWS[view])
            self.origin=Vector()
        self.basis=np.array([self.right,self.up,self.depth],dtype=np.float64)

    def local(self,pts):return (pts-np.array(self.origin))@self.basis.T

    def scale(self,loc):
        if not self.perspective:return np.ones(len(loc))
        if loc[:,2].min()<=1e-5:raise ValueError('图层在镜头后面，请先把它移到镜头前')
        return loc[:,2]

    def picture(self,scene):
        """(left, right, bottom, top) of the shot at depth one."""
        corners=[Vector(v) for v in self.lens.view_frame(scene=scene)]
        if self.perspective:corners=[v/-v.z for v in corners]
        xs,ys=[v.x for v in corners],[v.y for v in corners]
        return ((min(xs),max(xs)),(min(ys),max(ys)))


def reach(values,z):
    p=values if z is None else values/z
    return p.min(),p.max()

def travel(values,z,target,mode):
    """How far to move so that the low edge, middle or high edge lands on target."""
    if z is None:
        lo,hi=reach(values,z)
        return float(target-(lo if mode=='low' else hi if mode=='high' else (lo+hi)/2))
    if mode=='low':return float((target*z-values).max())
    if mode=='high':return float((target*z-values).min())
    a,b=float((target*z-values).min()),float((target*z-values).max())
    for _ in range(60):
        mid=(a+b)/2
        lo,hi=reach(values+mid,z)
        if (lo+hi)/2<target:a=mid
        else:b=mid
    return (a+b)/2


def gap_positions(rulers):
    """Keep the two outside objects in place. Return each object's low edge."""
    spans={ob:reach(*r) for ob,r in rulers.items()}
    row=sorted(spans,key=lambda ob:sum(spans[ob]))
    first,last=row[0],row[-1]
    start,end=spans[first][1],spans[last][0]
    inside=row[1:-1]
    gap=(end-start-sum(spans[o][1]-spans[o][0] for o in inside))/(len(row)-1)
    goals={first:spans[first][0],last:end}
    # Moving a solid sideways in perspective changes its apparent width.
    # Solve for the gap using the depths of the two silhouette vertices.
    # A fixed-width row (world, ortho or shot depth) takes only one pass.
    for _ in range(32):
        edge,slope=start,0.
        for o in inside:
            low=goals[o]=edge+gap
            values,z=rulers[o]
            slope+=1.
            if z is None:
                edge=low+(spans[o][1]-spans[o][0])
            else:
                moves=low*z-values
                i=moves.argmax()
                shifted=(values+moves[i])/z
                j=shifted.argmax()
                edge=shifted[j]
                slope*=z[i]/z[j]
        residual=edge+gap-end
        if abs(residual)<1e-9*max(1.,abs(start),abs(end)):return goals
        gap-=residual/(slope+1.)
    raise ValueError('无法等距排列，请检查物体范围')


def movable(ob,indices):
    from . import fx
    if ob.pm_lock or ob.library or not ob.is_editable:return '图层已锁定'
    if spatial.MODE in ob and spatial.BASE not in ob:return '请先启用路径的自由移动'
    if any(ob.lock_location[i] for i in indices):return '位置轴已锁定'
    if any(fx.blocked(ob,'location',i) for i in indices):return '位置由表达式控制'
    ad=ob.animation_data
    if ad and ad.nla_tracks:return '图层使用了 NLA 轨道'
    if any(c.lock or c.modifiers or c.sampled_points for c in spatial.tracks(ob,'location') if c.array_index in indices):return '位置曲线已锁定'
    return ''

def shift(ob,delta,scene,held):
    """Move by a world vector. An animated layer is keyed at the playhead, a path moves as a whole."""
    from . import defaults,value_refit
    if delta.length<1e-7:return False
    try:
        if ob.parent:
            parent=ob.parent.matrix_world if ob.parent_type=='OBJECT' else ob.matrix_world@ob.matrix_local.inverted()
            basis=(parent@ob.matrix_parent_inverse).to_3x3()
            step=basis.inverted()@delta
        else:
            basis=None
            step=delta.copy()
    except ValueError:
        held.append('父级变换不可逆')
        return False
    # A world axis can involve several local channels under a rotated parent.
    # Leave unrelated curves, key times and handles completely untouched.
    for i in range(3):
        # A quarter turn in Blender can leave a tiny non-zero cosine.
        scale=basis.col[i].length if basis is not None else 1.
        if abs(step[i])*scale<=delta.length*1e-7:step[i]=0.
    dest=ob.location+step
    indices={i for i in range(3) if dest[i]!=ob.location[i]}
    if not indices:return False
    why=movable(ob,indices)
    if why:
        held.append(why)
        return False
    frame=scene.frame_current_final
    tracks=[c for c in spatial.tracks(ob,'location') if c.keyframe_points and c.array_index in indices]
    if spatial.MODE in ob:
        ob.location=dest
        for c in tracks:
            for k in c.keyframe_points:k.co_ui.y+=step[c.array_index]
            c.update()
        return True
    refit=value_refit(ob,'location',frame)
    ob.location=dest
    for c in tracks:
        if not defaults.insert_key(ob,'location',c.array_index,frame):raise ValueError('插帧失败')
    refit()
    return True


def layers(view,ctx):
    names=view.layers or ([view.obj] if view.obj else [])
    found=[o for n in dict.fromkeys(names) if (o:=ctx.view_layer.objects.get(n))]
    if not found:raise ValueError('请先选择图层')
    return found

def ancestors(ob):
    n=0
    while ob.parent:
        ob=ob.parent
        n+=1
    return n

def align(view,ctx,op,target,facing):
    """Use the projected silhouette or the bounds along the actual world axes."""
    from . import CHANNEL_ERRORS
    try:
        if ctx.mode!='OBJECT':raise ValueError('请回到物体模式')
        if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
        scene=ctx.scene
        group=layers(view,ctx)
        axes,mode=ALIGNMENT[op]
        spread=mode=='spread'
        target=reference(op,target)
        if facing=='CAMERA' and not scene.camera:raise ValueError('没有活动摄像机，请切换到世界')
        if target=='PICTURE' and facing!='CAMERA':raise ValueError('画面基准需要摄像机')
        if target=='SELECTION' and len(group)<(3 if spread else 2):
            raise ValueError('均分至少选 3 个图层' if spread else '至少选 2 个图层')
        anchor=None
        if target=='ACTIVE':
            if len(group)<2:raise ValueError('至少选 2 个图层')
            anchor=next((o for o in group if o.name==view.obj),group[-1])
        # Never move the reference indirectly by translating its parent.
        for ref in (anchor,scene.camera if facing=='CAMERA' else None):
            if not ref:continue
            if ref==scene.camera and ref in group and facing=='CAMERA':
                raise ValueError('请先取消选择活动摄像机')
            parent=ref.parent
            while parent:
                if parent in group and parent!=anchor:raise ValueError('请先取消选择基准物体的父级')
                parent=parent.parent
        ctx.view_layer.update()
        frame=Frame(scene,facing)
        graph=ctx.evaluated_depsgraph_get()
        cloud={o:frame.local(points(o,graph)) for o in group}
        project=frame.perspective and axes!=(2,)
        if project:
            for loc in cloud.values():frame.scale(loc)  # Check the whole selection before moving any of it.
        def ruler(ob,axis):
            loc=cloud[ob]
            return loc[:,axis],frame.scale(loc) if project and axis!=2 else None
        goals={}
        for axis in axes:
            if spread:
                for o,low in gap_positions({o:ruler(o,axis) for o in group}).items():goals[o,axis]=low
                continue
            if target=='PICTURE':lo,hi=frame.picture(scene)[axis]
            elif target=='WORLD':
                here=frame.local(np.zeros((1,3)))
                lo=hi=float(here[0,axis]/(1 if axis==2 else frame.scale(here)[0]))
            else:
                spans=[reach(*ruler(o,axis)) for o in ([anchor] if anchor else group)]
                lo,hi=min(s[0] for s in spans),max(s[1] for s in spans)
            for o in group:goals[o,axis]={'low':lo,'high':hi,'mid':(lo+hi)/2}[mode]
        directions=(frame.right,frame.up,frame.depth)
        moved=0
        held=[]
        done=set()
        # Parents first. A child is measured again once its parent has moved.
        for o in sorted(group,key=ancestors):
            if o==anchor:continue
            above=o.parent
            while above and above not in done:above=above.parent
            if above:
                ctx.view_layer.update()
                cloud[o]=frame.local(points(o,ctx.evaluated_depsgraph_get()))
            delta=Vector()
            for axis in axes:
                values,z=ruler(o,axis)
                distance=travel(values,z,goals[o,axis],'low' if spread else mode)
                if abs(distance)>1e-7:delta+=directions[axis]*distance
            if shift(o,delta,scene,held):
                moved+=1
                done.add(o)
                ctx.view_layer.update()
        if moved:
            view.loosen_height()
            view.sync_handle()
            bpy.ops.ed.undo_push(message='PotatoKey · '+native('均分图层' if spread else '对齐图层'))
        if held:view.say(held[0] if len(held)==1 and not moved else f'{len(held)} 个图层没有移动：'+held[0])
        elif not moved:view.say('图层已在目标位置')
        return moved
    except CHANNEL_ERRORS as exc:
        view.say(str(exc))
        return 0


def order(count,kind):
    rows=list(range(count))
    if kind=='up':rows.reverse()
    elif kind=='random':
        first=rows[:]
        while count>2 and rows in (first,first[::-1]):random.shuffle(rows)
        if count==2:random.shuffle(rows)
    elif kind=='align':rows=[0]*count
    return rows

def stagger(view,ctx,kind,step,keys_only):
    """kind: down (lower layers later), up, random, align (all start at the playhead)."""
    from . import CHANNEL_ERRORS,object_curves,span,VIS
    try:
        if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
        scene=ctx.scene
        if view.marked:return stagger_keys(view,ctx,kind,step)
        chosen=set(view.layers) or {o.name for o in ctx.selected_objects}
        rows=[]
        from . import folders
        groups=folders.units(view,ctx) if view.layers and folders.chosen(view,ctx) else []
        if len(groups)<2:groups=[]
        for ob in mt.layer_order(ctx.view_layer.objects):
            if ob.name not in chosen:continue
            if ob.pm_lock:raise ValueError('请先解锁图层')
            if keys_only:
                times=[c.keyframe_points[0].co.x for c in object_curves(ob) if c.keyframe_points and c.data_path not in VIS]
                if times:rows.append((ob.name,min(times)))
            else:rows.append((ob.name,span(ob,scene)[0]))
        if len(rows)<(1 if kind=='align' else 2):
            raise ValueError('选中的图层还没有关键帧' if keys_only and chosen else '至少选 2 个图层')
        if groups:
            # Folders keep their inner timing and step as one layer each.
            times=dict(rows)
            order_of=[n for n,_ in rows]
            groups=[[n for n in g if n in times] for g in groups]
            groups=sorted((g for g in groups if g),key=lambda g:min(order_of.index(n) for n in g))
        else:groups=[[n] for n,_ in rows]
        times=dict(rows)
        rows=[(g,min(times[n] for n in g)) for g in groups]
        base=scene.frame_current if kind=='align' else min(t for _,t in rows)
        offsets=[base+n*step-t for n,(_,t) in zip(order(len(rows),kind),rows)]
        if not any(offsets):
            view.say('图层已在目标位置')
            return
        view.layer_edit('stagger',rows[0][0][0],value=json.dumps({'names':[n for g,_ in rows for n in g],'keys_only':keys_only,'offsets':[d for (g,_),d in zip(rows,offsets) for _ in g]}))
        view.loosen_height()
    except CHANNEL_ERRORS as exc:view.say(str(exc))

def stagger_keys(view,ctx,kind,step):
    """The selected keys only: per layer, or per property when one layer is involved."""
    from . import animated,refresh,vector_property,path_keys
    scene=ctx.scene
    groups={}
    lone=len({k[0] for k in view.marked})==1
    for fc,channel,ids,data in mt.key_groups(scene,view.marked,view.axes):
        name,path,axis=channel
        row=(path,-1 if vector_property(scene.objects[name],path,view.axes) else axis) if lone else name
        groups.setdefault(row,[]).append((fc,channel,ids,data))
    if lone:
        seen=[(p,a) for n,p,a in view.property_order if n==next(iter(view.marked))[0]]
        keys=sorted(groups,key=lambda r:seen.index(r) if r in seen else 999)
    else:
        names=[o.name for o in mt.layer_order(ctx.view_layer.objects)]
        keys=sorted(groups,key=names.index)
    if len(keys)<(1 if kind=='align' else 2):raise ValueError('至少选 2 个图层，或同一层的 2 条属性')
    starts=[min(data[j][0][0] for _,_,ids,data in groups[k] for j in ids) for k in keys]
    base=scene.frame_current if kind=='align' else min(starts)
    plan=[]
    marked=set()
    for n,k,start in zip(order(len(keys),kind),keys,starts):
        d=base+n*step-start
        for fc,channel,ids,data in groups[k]:
            times=[r[0][0] for r in data]
            for j in ids:
                times[j]=mt.f32(times[j]+d)
                marked.add((*channel,times[j]))
            if any(b-a<.01 for a,b in zip(times,times[1:])):raise ValueError('会重叠或越过其他关键帧，请调整选区')
            if d:plan.append((fc,ids,data,d))
    if not plan:
        view.say('关键帧已在目标位置')
        return
    with ExitStack() as undo:
        for fc,ids,data,d in plan:
            undo.callback(mt.restore,fc,data)
            for j in ids:
                k=fc.keyframe_points[j]
                (t,v),left,right,_=data[j]
                k.co=(t+d,v)
                k.handle_left=(left[0]+d,left[1])
                k.handle_right=(right[0]+d,right[1])
            mt.flush(fc)
        undo.pop_all()
    path_keys.seat_all(scene)
    view.marked=marked
    view.key_anchor=None
    view.retarget(ctx)
    view.speed_view=view.value_view=None
    refresh(scene)
    view.redraw_views()
    bpy.ops.ed.undo_push(message='PotatoKey · '+native('关键帧错帧'))


def null(ctx):
    """A free null when nothing is selected."""
    ctrl=bpy.data.objects.new(native('空对象'),None)
    ctrl.empty_display_type='CUBE'
    ctrl.empty_display_size=.35
    ctrl.pm_label=13
    col=ctx.view_layer.active_layer_collection.collection
    (col if col.is_editable and not col.library else ctx.scene.collection).objects.link(ctrl)
    ctx.view_layer.update()
    return ctrl
