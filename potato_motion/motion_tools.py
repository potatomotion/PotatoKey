"""Timeline retiming, relative paste and non-destructive layer controls."""
import bpy
import math
import struct
import uuid
from contextlib import ExitStack
from mathutils import Matrix, Vector


def f32(x):
    return struct.unpack('f',struct.pack('f',x))[0]


def writable(fc):
    from . import check_channel
    check_channel(fc)
    if fc.lock or fc.mute or (fc.group and (fc.group.lock or fc.group.mute)):
        raise ValueError('请先解锁并启用动画通道')


def key_groups(scene,selection,axes,read_only=False):
    from . import animated,guard,linked_keys,key_data
    groups={}
    for *channel,t in linked_keys(scene,selection,axes):
        groups.setdefault(tuple(channel),set()).add(t)
    for channel,times in groups.items():
        name,path,i=channel
        obj=scene.objects[name]
        if not read_only:guard(obj)
        matches=[fc for fc in animated(obj) if (fc.data_path,fc.array_index)==(path,i)]
        if len(matches)!=1:raise ValueError('通道已变更')
        fc=matches[0]
        if not read_only:writable(fc)
        data=[key_data(p) for p in fc.keyframe_points]
        ids=[j for j,r in enumerate(data) if r[0][0] in times]
        if len(ids)!=len(times):raise ValueError('请重新选择关键帧')
        yield fc,channel,ids,data


def flush(fc):
    fc.update()
    fc.id_data.update_tag()


def restore(fc,data):
    from . import write_key
    for k,row in zip(fc.keyframe_points,data):write_key(k,row,row[0][0])
    flush(fc)
    for k,(_,l,r,_) in zip(fc.keyframe_points,data):
        k.handle_left=l
        k.handle_right=r


# Independent of Ctrl+C. Only normalized tangents or scalar values are kept,
# never references to Blender keys (which expire after undo).
parts={}


def segment(data,j):
    if j<0 or j+1>=len(data):return None
    (t,v),_,right,attrs=data[j]
    (end,w),left,_,_=data[j+1]
    dt,dv=end-t,w-v
    if dt<=0:raise ValueError('关键帧间隔无效')
    if attrs[0]=='BEZIER':
        a=(right[0]-t)/dt
        b=(right[1]-v)/dv if abs(dv)>1e-9 else 0.
        c=(end-left[0])/dt
        d=(w-left[1])/dv if abs(dv)>1e-9 else 0.
    else:a=b=c=d=1/3
    return (attrs[0],attrs[1],*attrs[3:6]),(a,b),(c,d),abs(dv)


def part_jobs(scene,selection,axes,kind,read_only=False,jobs=None):
    if jobs is None:jobs=list(key_groups(scene,selection,axes,read_only))
    if kind!='curve':return jobs
    # Grouped XYZ rows can contain a single static key on companion axes.
    # Never invent keys or silently drop a separate, invalid target property.
    valid={channel[:2] for _,channel,_,data in jobs if len(data)>1}
    if not jobs or any(channel[:2] not in valid for _,channel,_,_ in jobs):
        raise ValueError('该通道只有一帧，没有缓动曲线' if read_only else '目标通道至少需要两个关键帧')
    return [job for job in jobs if len(job[3])>1]


def capture(scene,selection,axes,kind):
    parts.pop(kind,None)
    parts[kind]=capture_data(scene,selection,axes,kind)

def capture_data(scene,selection,axes,kind,jobs=None):
    if not selection:raise ValueError('请先选择关键帧')
    if len({k[:2] for k in selection})!=1:
        raise ValueError('请从一条属性复制，可同时粘贴到多条属性')
    channels={}
    for fc,(_,path,axis),ids,data in part_jobs(scene,selection,axes,kind,read_only=True,jobs=jobs):
        if kind=='value':
            channels[axis]=tuple(data[j][0][1] for j in ids)
        elif len(ids)==1:
            j=ids[0]
            channels[axis]=('point',segment(data,j-1),segment(data,j))
        else:
            if ids[-1]-ids[0]+1!=len(ids):raise ValueError('请选中连续的源关键帧')
            channels[axis]=('span',*(segment(data,j) for j in ids[:-1]))
    return channels


def choose_part(source,axis,kind):
    if len(source)==1:return next(iter(source.values()))
    if kind=='value':
        if axis not in source:raise ValueError('目标维度不匹配，请先分离维度再复制数值')
        return source[axis]
    # Static Y/Z tracks in a grouped position must not hide the actual
    # motion when pasting to a single animated component or opacity.
    def travel(row):return sum(s[3] for s in row[1:] if s)
    main=max(source.values(),key=travel)
    row=source.get(axis,main)
    return row if travel(row) else main


def set_segment(keys,j,style,outgoing=True,incoming=True):
    attrs,(a,b),(c,d),_=style
    p,q=keys[j],keys[j+1]
    mode,easing,amplitude,back,period=attrs
    if mode=='LINEAR' and p.interpolation=='BEZIER' and not (outgoing and incoming):
        # Set the intended vector before update_graph_curve pins other tangents.
        delta=(q.co-p.co)/3
        if outgoing:
            p.handle_right_type='VECTOR'
            p.handle_right=p.co+delta
        if incoming:
            q.handle_left_type='VECTOR'
            q.handle_left=q.co-delta
        return
    p.interpolation=mode
    if mode=='BEZIER':
        dt,dv=q.co-p.co
        if outgoing:
            p.handle_right_type='FREE'
            p.handle_right=(p.co.x+dt*a,p.co.y+dv*b)
        if incoming:
            q.handle_left_type='FREE'
            q.handle_left=(q.co.x-dt*c,q.co.y-dv*d)
    elif mode not in {'LINEAR','CONSTANT'}:
        p.easing,p.amplitude,p.back,p.period=easing,amplitude,back,period


def apply_part(fc,ids,row,kind,validate=False):
    from . import update_graph_curve,strays_at,settle_at
    keys=fc.keyframe_points
    if kind=='value':
        fits=None if validate else strays_at(fc)
        if len(row) not in (1,len(ids)):raise ValueError('请选择相同数量的目标帧，或只复制一个数值')
        for pos,j in enumerate(ids):
            value=row[pos%len(row)]
            if fc.data_path=='color' and fc.array_index==3 and not 0<=value<=1:
                raise ValueError('数值超出不透明度范围')
            # Move both grips vertically with the key, preserving its tangents.
            if not validate:keys[j].co_ui.y=value
        if not validate:
            fc.update()
            settle_at(fc,fits)
            flush(fc)
        return
    if len(keys)<2:raise ValueError('目标通道至少需要两个关键帧')
    touched=set()
    if row[0]=='point':
        if validate:return
        _,left,right=row
        def mirror(s):return s[0],s[2],s[1],s[3]
        for j in ids:
            if j:
                set_segment(keys,j-1,left or mirror(right),outgoing=False)
                touched.add(j-1)
            if j+1<len(keys):
                set_segment(keys,j,right or mirror(left),incoming=False)
                touched.add(j)
    else:
        intervals=[a for a,b in zip(ids,ids[1:]) if b==a+1]
        if len(ids)==1:intervals=[min(ids[0],len(keys)-2)]
        elif len(intervals)!=len(ids)-1:raise ValueError('请选中连续的目标关键帧')
        if len(row)-1 not in (1,len(intervals)):raise ValueError('源曲线和目标曲线的段数不一致')
        if validate:return
        for pos,j in enumerate(intervals):
            set_segment(keys,j,row[1+pos%(len(row)-1)])
            touched.add(j)
    update_graph_curve(fc,touched)
    fc.id_data.update_tag()


def paste_part(scene,selection,axes,kind):
    if not selection:raise ValueError('请选择已有的目标关键帧')
    if kind not in parts:raise ValueError('请先复制缓动曲线' if kind=='curve' else '请先复制数值')
    jobs=part_jobs(scene,selection,axes,kind)
    with ExitStack() as undo:
        for fc,channel,ids,data in jobs:
            row=choose_part(parts[kind],channel[2],kind)
            undo.callback(restore,fc,data)
            apply_part(fc,ids,row,kind)
        undo.pop_all()


class Stretch:
    def __init__(self,view,scene,meta,y,x):
        from . import animated,vector_property
        self.selection=view.marked.copy()
        self.origin=animated(scene.objects[meta[1]])[meta[2]].keyframe_points[meta[3]].co.x
        times={k[3] for k in self.selection}
        if len(times)<2 or self.origin not in (min(times),max(times)):
            raise ValueError('请选中至少两个时间点，Alt 拖动首帧或尾帧')
        self.pivot=max(times) if self.origin==min(times) else min(times)
        self.range=view.press_range
        self.last=(0,0)
        self.changed=False
        self.jobs=list(key_groups(scene,self.selection,view.axes))
        # Each moving key must stay on its own side of every stationary key.
        self.lo,self.hi=.000001,math.inf
        grouped={}
        for fc,channel,ids,data in self.jobs:
            name,path,i=channel
            token=(name,path,-1 if vector_property(scene.objects[name],path,view.axes) else i)
            if token not in grouped:
                grouped[token]={k.co.x:False for c in animated(scene.objects[name])
                    if c.data_path==path and (token[2]<0 or c.array_index==i) for k in c.keyframe_points}
            for j in ids:grouped[token][data[j][0][0]]=True
        for group in grouped.values():
            rows=[(-1048574.01,False),*sorted(group.items()),(1048574.01,False)]
            for (a,sa),(b,sb) in zip(rows,rows[1:]):
                slope=(b-self.pivot)*sb-(a-self.pivot)*sa
                if not slope:continue
                bound=1+(min(.01,b-a)-(b-a))/slope
                if slope>0:self.lo=max(self.lo,bound)
                else:self.hi=min(self.hi,bound)

    def move(self,dt,dy):
        span=self.origin-self.pivot
        scale=max(self.lo,min(self.hi,1+dt/span))
        if scale<=0:return None
        if abs(scale-1)<1.e-9:
            if not self.changed:return None
            self.restore()
            return self.selection.copy()
        if self.last[0]==(scale-1)*span:return None
        marked=set()
        plan=[]
        for fc,channel,ids,data in self.jobs:
            if len(data)!=len(fc.keyframe_points):raise ValueError('关键帧已变更')
            times=[r[0][0] for r in data]
            for j in ids:times[j]=f32(self.pivot+(times[j]-self.pivot)*scale)
            if any(b<=a for a,b in zip(times,times[1:])):return None
            plan.append((fc,channel,ids,data,times))
        self.changed=True
        self.last=((scale-1)*span,0)
        for fc,channel,ids,data,times in plan:
            for j in ids:
                k=fc.keyframe_points[j]
                (t,v),l,r,_=data[j]
                new=times[j]
                k.co=(new,v)
                def handle(h,adj):
                    ratio=(times[adj]-new)/(data[adj][0][0]-t) if 0<=adj<len(data) else scale
                    return new+(h[0]-t)*ratio,h[1]
                k.handle_left=handle(l,j-1)
                k.handle_right=handle(r,j+1)
                if (*channel,t) in self.selection:marked.add((*channel,new))
            flush(fc)
        return marked

    def restore(self):
        if self.changed:
            for fc,_,_,data in self.jobs:restore(fc,data)
        self.changed=False
        self.last=(0,0)


def reversal_plan(scene,selection,axes,jobs=None):
    times={k[3] for k in selection}
    if len(times)<2:raise ValueError('请选择至少两个时间点')
    total=min(times)+max(times)
    plans=[]
    marked=set()
    if jobs is None:jobs=key_groups(scene,selection,axes)
    for fc,channel,ids,data in jobs:
        dest=[r[0][0] for r in data]
        changes=[]
        for j,src in zip(ids,reversed(ids)):
            (t,v),l,r,attrs=data[src]
            new=dest[j]=f32(total-t)
            attrs=list(attrs)
            attrs[6],attrs[7]=attrs[7],attrs[6]
            attrs[9],attrs[10]=attrs[10],attrs[9]
            # Interpolation describes the outgoing interval, not the point.
            segment=data[src-1][3] if src-1 in ids else data[j][3]
            for field in (0,1,3,4,5):attrs[field]=segment[field]
            if src-1 in ids:
                attrs[1]={'EASE_IN':'EASE_OUT','EASE_OUT':'EASE_IN'}.get(attrs[1],attrs[1])
            changes.append((j,((new,v),(new+t-r[0],r[1]),(new+t-l[0],l[1]),attrs)))
            marked.add((*channel,new))
        if any(b-a<.0001 for a,b in zip(dest,dest[1:])):
            raise ValueError('时间反转会越过未选的关键帧，请扩大选区')
        plans.append((fc,data,changes))
    return plans,marked

def reverse_time(scene,selection,axes):
    from . import write_key
    plans,marked=reversal_plan(scene,selection,axes)
    with ExitStack() as undo:
        for fc,data,changes in plans:
            undo.callback(restore,fc,data)
            for j,row in changes:write_key(fc.keyframe_points[j],row,row[0][0])
            flush(fc)
        undo.pop_all()
    return marked


def remove_new_tracks(obj,original,had_ad,had_action):
    ad=obj.animation_data
    if not ad or not ad.action:return
    action=ad.action
    if not had_action:
        ad.action=None
        if not had_ad:obj.animation_data_clear()
        if not action.users:bpy.data.actions.remove(action)
    elif ad.action_slot:
        for layer in action.layers:
            for strip in layer.strips:
                bag=strip.channelbag(ad.action_slot)
                if bag:
                    for fc in list(bag.fcurves):
                        if fc.as_pointer() not in original:bag.fcurves.remove(fc)


def protect_tracks(stack,obj):
    from . import curves
    ad=obj.animation_data
    stack.callback(remove_new_tracks,obj,{c.as_pointer() for c in curves(obj)},bool(ad),bool(ad and ad.action))


def offset_rows(obj,clipboard):
    from . import curves,guard,layer_props,fx
    guard(obj)
    allowed={p for _,p,_,_ in layer_props(obj,list(curves(obj)),True)}
    tracks={(fc.data_path,fc.array_index):fc for fc in curves(obj)}
    converted=[]
    missing=[]
    for uid,path,axis,data in clipboard:
        if path not in allowed or path in ('rotation_quaternion','delta_rotation_quaternion','rotation_axis_angle') or (path=='color' and axis!=3):
            raise ValueError('偏移粘贴支持位置、欧拉旋转、缩放和不透明度')
        if fx.state(obj,path,axis):raise ValueError('目标通道已有表达式')
        fc=tracks.get((path,axis))
        if fc:writable(fc)
        else:missing.append((path,axis))
        base=getattr(obj,path)[axis]
        delta=base-data[0][0][1]
        rows=[]
        for co,l,r,attrs in data:
            if path=='color' and not 0<=co[1]+delta<=1:raise ValueError('偏移后的不透明度超出 0–100%')
            rows.append(((co[0],co[1]+delta),(l[0],l[1]+delta),(r[0],r[1]+delta),attrs))
        converted.append((uid,path,axis,tuple(rows)))
    return converted,missing


def paste_targets(ctx,clipboard,names):
    """Clipboard rows for the layers they go to, and the layers that are not the source.

    One copied layer goes to every selected layer, several go to as many others in list order."""
    objects={o.session_uid:o for o in ctx.scene.objects}
    rank={o.session_uid:i for i,o in enumerate(layer_order(ctx.view_layer.objects))}
    order=lambda uids:sorted(uids,key=lambda uid:rank.get(uid,len(rank)))
    sources=order({row[0] for row in clipboard})
    chosen=order({o.session_uid for n in names if (o:=ctx.view_layer.objects.get(n))})
    if not chosen or set(chosen)<=set(sources) or len(sources)==1 and sources[0] in chosen:
        if any(uid not in objects for uid in sources):raise ValueError('找不到原图层，请选择要粘贴到的图层')
        return clipboard,set()
    if len(sources)==1:pairs=[(sources[0],uid) for uid in chosen]
    elif len(sources)==len(chosen):pairs=list(zip(sources,chosen))
    else:raise ValueError(f'复制了 {len(sources)} 个图层的关键帧，请选择 {len(sources)} 个图层再粘贴')
    return tuple((goal,*row[1:]) for uid,goal in pairs for row in clipboard if row[0]==uid),{goal for uid,goal in pairs if goal!=uid}


def companions(ob):
    """Data that can hold animation for a layer."""
    found=[ob.data,getattr(ob.data,'shape_keys',None)]
    for slot in ob.material_slots:
        if slot.material:found+=slot.material,slot.material.node_tree
    return [x for x in found if x]


def direct_paste(scene,clipboard,foreign):
    """Paste over keys at the same frames, and start channels the layer does not animate yet.

    Another layer takes what it has. Returns the pasted keys and the number of channels left out."""
    from . import curves,related_curves,props,opacity,comps,paste_keyframes,action_slot_shared,OPACITY_TYPES,VIS
    if not clipboard:raise ValueError('请先在 PotatoKey 中复制关键帧')
    objects={o.session_uid:o for o in scene.objects}
    rows,create,reasons=[],[],[]
    for uid,path,axis,data in clipboard:
        ob=objects.get(uid)
        if not ob:raise ValueError('找不到原图层，请重新复制')
        if ob.pm_lock or ob.library or not ob.is_editable:raise ValueError(f'「{ob.name}」已锁定或来自链接库')
        try:
            owner,raw=ob,path
            if path.startswith('@'):
                source,_,raw=path[1:].partition(':')
                source=int(source)
                near=companions(ob)
                if uid in foreign:
                    # The same material already moves with the copied layer.
                    if any(x.session_uid==source for x in near):raise ValueError('两个图层共用同一份数据')
                    live=[c.owner for c in related_curves(ob,True) if c.curve.data_path==raw and c.array_index==axis]
                    owner=(live or [x for x in near if resolves(x,raw,axis)] or [None])[0]
                    if owner and (owner.library or owner.users-int(owner.use_fake_user)>1):raise ValueError('多个对象共用此数据，请先独立化')
                else:owner=next((x for x in near if x.session_uid==source),None)
                if owner:path=f'@{owner.session_uid}:{raw}'
                elif uid not in foreign:owner=ob  # A modifier's data: only its existing channel will do.
            if not owner:raise ValueError('目标图层没有这个属性')
            loose=raw!=path and owner==ob
            if not any((c.data_path,c.array_index)==(path if loose else raw,axis) for c in (related_curves(ob,True) if loose else curves(owner))):
                if loose or not resolves(owner,raw,axis):raise ValueError('目标图层没有这个属性')
                if owner==ob:
                    moves=raw.removeprefix('delta_') in ('location','rotation_euler','rotation_quaternion','rotation_axis_angle','scale')
                    if moves and raw not in {p for p,_,_ in props(ob)} or raw=='color' and ob.type not in OPACITY_TYPES and not comps.is_layer(ob) or (
                            raw in VIS and ob.pm_span):raise ValueError('目标图层没有这个属性')
                ad=owner.animation_data
                if ad and (ad.nla_tracks or ad.action and (ad.action.library or action_slot_shared(owner))):raise ValueError('目标通道被锁定、共享或由其他动画控制')
                if ad and any(c.data_path==raw and c.array_index==axis for c in ad.drivers):raise ValueError('目标通道已有表达式')
                create.append((ob,owner,raw,axis))
        except ValueError as exc:
            if uid not in foreign:raise
            reasons.append(str(exc))
            continue
        rows.append((uid,path,axis,data))
    if not rows:raise ValueError(reasons[0])
    with ExitStack() as undo:
        for owner in dict.fromkeys(owner for _,owner,_,_ in create):protect_tracks(undo,owner)
        for ob,owner,raw,axis in create:
            array=hasattr(owner.path_resolve(raw),'__len__')
            if not owner.keyframe_insert(raw,index=axis if array else -1,frame=scene.frame_current_final):raise ValueError('无法创建目标通道')
            next(c for c in curves(owner) if (c.data_path,c.array_index)==(raw,axis)).keyframe_points.clear()
        def prepare():
            for ob in dict.fromkeys(ob for ob,owner,raw,_ in create if owner==ob and raw=='color'):
                revert=opacity(ob)
                if revert:undo.callback(revert)
        pasted=paste_keyframes(scene,rows,replace=True,before_write=prepare)
        undo.pop_all()
    return pasted,len(reasons)


def resolves(owner,path,axis):
    try:value=owner.path_resolve(path)
    except ValueError:return False
    if isinstance(value,str):return False
    return axis<len(value) if hasattr(value,'__len__') else not axis and isinstance(value,(int,float))


def offset_paste(scene,clipboard,target):
    from . import curves,paste_keyframes,opacity
    if not clipboard:raise ValueError('请先在 PotatoKey 中复制关键帧')
    groups={}
    for row in clipboard:groups.setdefault(row[0],[]).append(row)
    objects={o.session_uid:o for o in scene.objects}
    if len(groups)>1 and target:raise ValueError('多图层动画只能偏移粘贴回原图层')
    converted=[]
    create=[]
    for uid,rows in groups.items():
        obj=scene.objects.get(target) if target else objects.get(uid)
        if not obj:raise ValueError('找不到目标图层，请重新复制')
        values,missing=offset_rows(obj,rows)
        converted.extend(values)
        if missing:create.append((obj,missing))
    # Make one paste plan so a later layer cannot fail after the first was committed.
    with ExitStack() as undo:
        for obj,missing in create:
            protect_tracks(undo,obj)
            for path,i in missing:
                if not obj.keyframe_insert(path,index=i,frame=scene.frame_current_final):
                    raise ValueError('无法创建目标通道')
                fc=next(c for c in curves(obj) if (c.data_path,c.array_index)==(path,i))
                fc.keyframe_points.clear()
        def prepare():
            for obj,missing in create:
                if any(p=='color' for p,i in missing):
                    revert=opacity(obj)
                    if revert:undo.callback(revert)
        result=paste_keyframes(scene,converted,target,True,before_write=prepare)
        undo.pop_all()
        return result


def selected(view,ctx):
    names=view.layers or ([view.obj] if view.obj else [])
    if not names:raise ValueError('请先选择图层')
    objects=[ctx.view_layer.objects.get(n) for n in dict.fromkeys(names)]
    if any(not o or not o.is_editable or o.pm_lock or o.library or o.override_library or len(o.users_scene)!=1 for o in objects):
        raise ValueError('请先解锁图层，并排除链接或跨场景共用的对象')
    return objects


def corners(obj,world):
    if obj.instance_type=='COLLECTION' and obj.instance_collection:
        col=obj.instance_collection
        origin=world@Matrix.Translation(-col.instance_offset)
        for child in col.all_objects:
            if child.type not in {'LIGHT','CAMERA'} and not child.hide_render:
                yield from corners(child,origin@child.matrix_world)
        return
    box=obj.bound_box
    if box and any(tuple(v)!=(-1.,-1.,-1.) for v in box):
        for v in box:yield world@Vector(v)
    else:yield world.translation


def center(points,plane='',index=4):
    coords=list(zip(*points))
    if len(coords)!=3:raise ValueError('没有可用的包围盒')
    fac=[.5,.5,.5]
    if plane:
        i,j={'XZ':(0,2),'XY':(0,1),'YZ':(1,2)}[plane]
        fac[i]=(index%3)/2
        fac[j]=1-(index//3)/2
    return Vector(min(v)+(max(v)-min(v))*f for v,f in zip(coords,fac))


def reset_parent(obj,parent,inverse):
    obj.parent=parent
    obj.matrix_parent_inverse=inverse


PIVOT='_pm_pivot'


def anchor_ref(obj):
    while obj.get(PIVOT):
        if len(obj.children)!=1:raise ValueError('请直接选择要设置锚点的物体')
        obj=obj.children[0]
    return obj


def control_targets(objects):
    roots=[]
    for obj in objects:
        parent=obj.parent
        while parent and parent not in objects:parent=parent.parent
        if not parent:roots.append(obj)
    if any((o.parent and o.parent_type!='OBJECT') or o.constraints or o.rigid_body for o in roots):
        raise ValueError('暂不支持骨骼父级、约束或刚体对象')
    if len({o.parent for o in roots})>1:
        raise ValueError('请选择同一父级下的图层，避免破坏原有父级动画')
    ref=roots[0]
    collection=next((c for c in ref.users_collection if c.is_editable and not c.library),None)
    if not collection:raise ValueError('没有可写入的集合')
    return roots,collection


def control(ctx,objects,plane='',index=4,locations=None):
    ctx.view_layer.update()
    if plane:
        from . import origins
        refs=list(dict.fromkeys(anchor_ref(o) for o in objects))
        targets=[locations[o] if locations is not None else o.matrix_world@center(corners(o,Matrix.Identity(4)),plane,index) for o in refs]
        origins.apply(ctx,refs,targets)
        return refs
    # Only the explicit master controller command creates an Empty.
    roots,collection=control_targets(objects)
    ref=roots[0]
    parent=ref.parent
    location=center(pt for o in objects for pt in corners(o,o.matrix_world))
    with ExitStack() as undo:
        ctrl=bpy.data.objects.new('总控 · '+ref.name,None)
        undo.callback(bpy.data.objects.remove,ctrl,do_unlink=True)
        ctrl.empty_display_type='CUBE'
        ctrl.empty_display_size=.35
        ctrl.pm_label=13
        collection.objects.link(ctrl)
        ctrl.parent=parent
        ctrl.location=parent.matrix_world.inverted()@location if parent else location
        offset=Matrix.Translation(-ctrl.location)
        for o in roots:
            inv=o.matrix_parent_inverse.copy()
            undo.callback(reset_parent,o,parent,inv)
            reset_parent(o,ctrl,offset@inv if parent else offset)
        ctx.view_layer.update()
        undo.pop_all()
    return [ctrl]


def private_action(owner,copies):
    ad=owner.animation_data
    if ad and ad.action:
        handle=ad.action_slot_handle
        action=ad.action.copy()
        copies.append(action)
        ad.action=action
        ad.action_slot_handle=handle


def discard(objects,materials,actions):
    for obj in objects:bpy.data.objects.remove(obj,do_unlink=True)
    for mat in materials:
        if not mat.users:bpy.data.materials.remove(mat)
    for action in actions:
        if not action.users:bpy.data.actions.remove(action)


CUT='_pm_cut_order'
SOURCE='_pm_source_span'

def source_span(ob,scene,a,b):
    if ob.pm_span:
        saved=ob.get(SOURCE)
        if saved is not None:
            return min(a,saved[0]),max(b,saved[1])
        # Legacy layers lack move history. Infer only a shorter, contained strip.
        from .workarea import comp
        first,last=comp(scene)
        if first<=a<=b<=last:return first,last
    return a,b

def mobility(group,scene,op,keys_only=False):
    """How each layer follows a dragged strip, and why the others cannot.

    'span': it gets new in and out points. 'own': hidden or with a visibility animation of its own, which
    moves along and stays in charge inside the strip. 'all': one action moves the strips of several layers."""
    from . import guard,check_span,action_slot_shared,driven,OWN
    modes,kept={},{}
    members=set(group)
    batch=len(group)>1 and op!='stagger'
    for ob in group:
        try:
            guard(ob,True)
            ad=ob.animation_data
            shared=action_slot_shared(ob)
            if shared and not (batch and op=='move' and set(ad.action_slot.users())<=members):
                raise ValueError('多个对象共用同一动画槽，请先独立化')
            if keys_only:
                modes[ob.name]='keys'
                continue
            if driven(ob):
                # An expression can not be trimmed, but it follows what it reads.
                if op in ('left','right'):raise ValueError('图层使用了外部驱动')
                modes[ob.name]='own'
                continue
            try:
                check_span(ob,scene)
                modes[ob.name]='span' if not shared else 'all' if ob.pm_span and OWN not in ob else 'own'
            except ValueError:modes[ob.name]='own'
        except ValueError as exc:
            if not batch:raise
            kept[ob.name]=str(exc)
    return modes,kept

def followers(steps):
    """Tells whether an object outside of every scene is only on screen through layers that all move alike,
    such as the source of collection instances."""
    alike=len(set(steps.values()))==1
    users=None
    def follows(ob):
        nonlocal users
        if not alike or ob.users_scene:return False
        if users is None:users=bpy.data.user_map()
        seen={ob}
        pending=[ob]
        while pending:
            for user in users.get(pending.pop(),()):
                if user in seen or user in steps:continue
                if isinstance(user,bpy.types.Scene) or isinstance(user,bpy.types.Object) and user.users_scene:return False
                seen.add(user)
                pending.append(user)
        return True
    return follows

def carried(steps,scene):
    """Animated materials, lenses, lights and other data that belong to the moving layers.

    steps: layer -> frames. Returns {id: (owner, curves, frames)} and {layer name: reason} for data that has to stay."""
    from . import related_curves,check_curve,action_slot_shared
    found={}
    for ob,d in steps.items():
        for fc in related_curves(ob):
            row=found.setdefault(fc.owner.session_uid,(fc.owner,ob,[],set(),set(),[]))
            if row[1]==ob:row[2].append(fc)
            row[3].add(d)
            row[4].add(ob.name)
            if fc.shared:row[5].append(True)
    if not found:return {},{}
    held=set()
    if any(row[5] for row in found.values()):
        follows=followers(steps)
        for ob in bpy.data.objects:
            if ob not in steps and not follows(ob):held.update(fc.owner.session_uid for fc in related_curves(ob))
        def visit(tree,seen):
            if not tree or tree.session_uid in seen:return
            seen.add(tree.session_uid)
            for node in tree.nodes:
                if node.type=='GROUP':visit(node.node_tree,seen)
        for world in bpy.data.worlds:visit(world.node_tree,held)
        for other in bpy.data.scenes:visit(getattr(other,'compositing_node_group',None),held)
    out,kept={},{}
    for uid,(owner,_,rows,frames,names,_) in found.items():
        try:
            if owner.library or not owner.is_editable or rows[0].id_data.library:raise ValueError('链接数据不可编辑')
            if uid in held or len(frames)>1:raise ValueError('多个对象共用此数据，请先独立化')
            if action_slot_shared(owner):raise ValueError('多个对象共用同一动画槽，请先独立化')
            if owner.animation_data.nla_tracks:raise ValueError('数据使用了 NLA 轨道')
            for fc in rows:check_curve(fc,True)
            out[uid]=owner,[fc.curve for fc in rows],next(iter(frames))
        except ValueError as exc:kept.update((n,str(exc)) for n in names)
    return out,kept

def trim_regions(start,end,a,b,left,right,X):
    for first,last in ((start,a),(b+1,end+1)):
        if last<=first:continue
        x,z=max(left,X(first)),min(right,X(last))
        if z>x:yield x,z


def stack_id(ob):
    if ob.library or not ob.is_editable:
        return uuid.uuid5(uuid.NAMESPACE_URL,ob.name_full).hex
    return ob.get('_pm_layer_id','')

def store_order(scene,names):
    from . import folders
    folders.store(scene,names)

def layer_order(objects,scene=None):
    # The Outliner's order, so both lists always agree.
    from . import folders
    return iter(folders.order(objects,scene or bpy.context.scene))

def stack_order(names,moving,where):
    selected=set(moving)
    if where in ('up','down'):
        seq=names[:] if where=='up' else names[::-1]
        for j in range(1,len(seq)):
            if seq[j] in selected and seq[j-1] not in selected:
                seq[j-1],seq[j]=seq[j],seq[j-1]
        return seq if where=='up' else seq[::-1]
    index=0 if where=='top' else len(names) if where=='bottom' else where
    tail=[n for n in names if n not in selected]
    k=sum(n not in selected for n in names[:index])
    return tail[:k]+[n for n in names if n in selected]+tail[k:]

def split_order(objects):
    # A split creates a separate Blender ID at the end of a collection.
    # List both halves together.
    groups={}
    ordered=[]
    for obj in objects:
        key=obj.get(CUT) if obj.pm_span else None
        if not isinstance(key,str) or len(key)<32:
            ordered.append(obj)
            continue
        family=key[:32]
        if family not in groups:
            groups[family]=[]
            ordered.append(groups[family])
        groups[family].append((key,obj))
    for item in ordered:
        if isinstance(item,list):
            for _,obj in sorted(item,key=lambda pair:pair[0]):yield obj
        else:yield item


def split_spans(ctx,objects):
    from . import guard,span,check_span,curves,VIS
    s=ctx.scene
    cut=s.frame_current
    if s.frame_subframe:raise ValueError('请将播放头放在整数帧')
    spans={}
    for ob in objects:
        guard(ob)
        check_span(ob,s)
        a,b=span(ob,s)
        if not a<cut<=b:raise ValueError('播放头必须位于每个所选图层的入点之后、出点以内')
        if ob==s.camera or any(m.camera==ob for m in s.timeline_markers):
            raise ValueError('不能分割活动摄像机或标记摄像机')
        if ob.rigid_body or any(c not in objects for c in ob.children):
            raise ValueError('请排除刚体，并一并选中所有子图层')
        if any(not c.is_editable or c.library for c in ob.users_collection):
            raise ValueError('无法写入来源集合')
        for fc in curves(ob):
            if fc.data_path in VIS:writable(fc)
        spans[ob]=(a,b)
    return spans

def split(ctx,objects):
    from . import setspan,solid_driver,refresh
    s=ctx.scene
    cut=s.frame_current
    spans=split_spans(ctx,objects)
    copies={}
    materials=[]
    actions=[]
    with ExitStack() as undo:
        undo.callback(discard,copies.values(),materials,actions)
        for ob,(a,b) in spans.items():
            new=copies[ob]=ob.copy()
            new.name=ob.name+' · 后段'
            private_action(new,actions)
            for col in ob.users_collection:col.objects.link(new)
            for slot in new.material_slots:
                mat=slot.material
                if not mat:continue
                if not (solid_driver(mat,ob) or mat.animation_data or
                        (mat.node_tree and mat.node_tree.animation_data)):continue
                inst=mat.copy()
                materials.append(inst)
                slot.link='OBJECT'
                slot.material=inst
                for owner in (inst,inst.node_tree):
                    if not owner:continue
                    private_action(owner,actions)
                    if owner.animation_data:
                        for fc in owner.animation_data.drivers:
                            for var in fc.driver.variables:
                                for target in var.targets:
                                    if target.id==ob:target.id=new
            new[SOURCE]=source_span(ob,s,a,b)
            setspan(new,cut,b)
        for ob,new in copies.items():
            if ob.parent in copies:
                new.parent=copies[ob.parent]
                new.matrix_parent_inverse=ob.matrix_parent_inverse.copy()
        for ob,(a,b) in spans.items():
            protect_tracks(undo,ob)
            key=ob.get(CUT)
            if key is None:
                key=uuid.uuid4().hex
                undo.callback(ob.__delitem__,CUT)
            else:undo.callback(ob.__setitem__,CUT,key)
            ob[CUT]=key+'0'
            copies[ob][CUT]=key+'1'
            for attr in ('pm_span','pm_in','pm_out','hide_viewport','hide_render'):
                undo.callback(setattr,ob,attr,getattr(ob,attr))
            if ob.pm_span:undo.callback(setspan,ob,a,b)
            if SOURCE not in ob:
                ob[SOURCE]=source_span(ob,s,a,b)
                undo.callback(ob.__delitem__,SOURCE)
            setspan(ob,a,cut-1)
        from . import path_keys
        for new in copies.values():path_keys.own(new)
        refresh(s)
        undo.pop_all()
    store_order(s,[o.name for o in split_order(layer_order(s.objects,s))])
    return list(copies.values())


def command(view,ctx,op):
    from . import CHANNEL_ERRORS,path_keys
    try:
        if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.drag:
            raise ValueError('请停止播放并回到物体模式')
        if op=='time_reverse':
            view.marked=reverse_time(ctx.scene,view.marked,view.axes)
            path_keys.seat_all(ctx.scene)
            view.retarget(ctx)
            view.speed_view=view.value_view=None
            view.key_anchor=None
            view.sync_handle()
            label='关键帧时间反转'
        else:
            if not op.startswith('pivot') and (view.solo or any(space.local_view for _,space in view.solo_areas())):
                raise ValueError('请先退出独显或局部视图')
            if op=='controller' and not view.layers and not view.obj:
                from .arrange import null
                view.apply_layer_selection(ctx,[null(ctx).name])
                view.reveal=True
                bpy.ops.ed.undo_push(message='PotatoKey · 新建空对象')
                return
            objects=selected(view,ctx)
            if op=='pivot':
                view.popup=('pivot',objects[0].name,*getattr(view,'mouse',(100,view.H)))
                view.pop_hits=[]
                return
            if op=='split_layer':
                made=split(ctx,objects)
                label='分割图层'
            elif op=='controller:each':
                for o in objects:control_targets([o])
                made=[c for o in objects for c in control(ctx,[o])]
                label='每层各绑一个空对象'
            else:
                plane,idx=op.split(':')[1:] if op.startswith('pivot:') else ('',4)
                made=control(ctx,objects,plane,int(idx))
                if plane:view.sync_handle()
                label='锚点' if plane else '新建控制空对象'
            view.mode=0
            view.only=False
            view.search=''
            view.apply_layer_selection(ctx,[o.name for o in made])
            view.reveal=True
        bpy.ops.ed.undo_push(message='PotatoKey · '+label)
    except CHANNEL_ERRORS as ex:
        view.report({'WARNING'},str(ex))

