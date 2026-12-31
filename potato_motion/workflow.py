"""Timeline operations shared by the panel, menus and keyboard."""
import math
import json
import time
from contextlib import ExitStack
import bpy
from bpy.props import BoolProperty, FloatProperty, CollectionProperty, StringProperty
from . import motion_tools as mt, expressions as fx
from . import (CHANNEL_ERRORS, animated, props, factor, refresh, update_graph_curve,
               speed_tangent, tangent_rate, tangent_influence, continuous, bound, CORNER, PLAIN_AMPLITUDE, shape,
               vector_property, RelatedCurve, additional_groups, layer_props, describe_channel)
from .language import native


def alignment_plan(view,ctx,mode,jobs=None):
    scene=ctx.scene
    if jobs is None:jobs=list(mt.key_groups(scene,view.marked,view.axes))
    times=sorted({t for *_,t in view.marked})
    if not jobs:raise ValueError('请先选中关键帧')
    spread=mode=='spread'
    if spread and len(times)<3:raise ValueError('均匀分布至少需要三个时间点')
    targets={t:times[0]+(times[-1]-times[0])*j/max(1,len(times)-1) for j,t in enumerate(times)}
    anchor={'first':times[0],'last':times[-1]}.get(mode,scene.frame_current+scene.frame_subframe)
    groups={}
    for fc,(name,path,axis),ids,data in jobs:
        token=(name,path,-1 if vector_property(scene.objects[name],path,view.axes) else axis)
        groups.setdefault(token,[]).append((fc,(name,path,axis),ids,data))
    plan=[]
    marked=set()
    for (name,path,axis),group in groups.items():
        selected={data[j][0][0] for _,_,ids,data in group for j in ids}
        offset=anchor-(max if mode=='last' else min)(selected)
        dest={t:mt.f32(targets[t] if spread else t+offset) for t in selected}
        # Validate the union, including channels without selected keys.
        before=sorted({k.co.x for fc in animated(scene.objects[name]) if fc.data_path==path
                       and (axis<0 or fc.array_index==axis) for k in fc.keyframe_points})
        after=[dest.get(t,t) for t in before]
        if any(abs(t)>1048574 for t in after) or any(b<=a or (b-a<.01 and b-a<q-p-1e-6)
                for a,b,p,q in zip(after,after[1:],before,before[1:])):
            raise ValueError('会重叠或越过其他关键帧，请调整选区')
        for fc,channel,ids,data in group:
            for j in ids:marked.add((*channel,dest[data[j][0][0]]))
            if any(dest[data[j][0][0]]!=data[j][0][0] for j in ids):
                plan.append((fc,ids,data,dest))
    return plan,marked

def align(view,ctx,mode):
    scene=ctx.scene
    spread=mode=='spread'
    plan,marked=alignment_plan(view,ctx,mode)
    if not plan:return
    with ExitStack() as undo:
        for fc,ids,data,dest in plan:
            undo.callback(mt.restore,fc,data)
            for j in ids:
                k=fc.keyframe_points[j]
                (t,v),left,right,_=data[j]
                delta=dest[t]-t
                k.co=(dest[t],v)
                k.handle_left=(left[0]+delta,left[1])
                k.handle_right=(right[0]+delta,right[1])
            mt.flush(fc)
            if len(fc.keyframe_points)!=len(data):raise ValueError('关键帧间隔太小')
        undo.pop_all()
    view.marked=marked
    view.key_anchor=None
    view.retarget(ctx)
    view.speed_view=view.value_view=None
    refresh(scene)
    view.redraw_views()
    bpy.ops.ed.undo_push(message='PotatoKey · '+native('均匀分布' if spread else '关键帧对齐'))


def side_values(keys,j,incoming,unit):
    seg=j-1 if incoming else j
    if not 0<=seg<len(keys)-1:return None
    p,q=keys[seg],keys[seg+1]
    if p.interpolation=='LINEAR':
        dt=q.co.x-p.co.x
        return (abs((q.co.y-p.co.y)/dt)*unit if abs(dt)>1e-9 else 0.),100/3
    if p.interpolation!='BEZIER':return 0.,100/3
    return abs(tangent_rate(keys[j],incoming))*unit,100*tangent_influence(keys,j,incoming)


class PM_VelocityRow(bpy.types.PropertyGroup):
    incoming:FloatProperty(min=0,precision=5)
    outgoing:FloatProperty(min=0,precision=5)
    left:FloatProperty(min=.1,max=100,precision=3,subtype='PERCENTAGE')
    right:FloatProperty(min=.1,max=100,precision=3,subtype='PERCENTAGE')
    linked:BoolProperty()


def velocity_jobs(ctx,token):
    name,path,i,t=json.loads(token)
    jobs=list(mt.key_groups(ctx.scene,{(name,path,i,t)},{(name,path)} if i>=0 else set()))
    if not jobs:raise ValueError('请选中关键帧')
    return sorted(jobs,key=lambda job:job[1][2])


def units(scene,channel):
    return factor(*channel[1:])*scene.render.fps/scene.render.fps_base


def write_speed(fc,j,before,row,unit):
    keys=fc.keyframe_points
    segments=set()
    for incoming in (True,False):
        seg=j-int(incoming)
        if not 0<=seg<len(keys)-1:continue
        rate=row.incoming if incoming or row.linked else row.outgoing
        influence=row.left if incoming else row.right
        prev=before[0 if incoming else 1]
        if (row.linked==before[2] and rate==prev[0] and influence==prev[1]):continue
        p,q=keys[seg],keys[seg+1]
        if q.co.y==p.co.y and rate:raise ValueError('静止段的速度只能为零')
        if p.interpolation=='LINEAR':
            shape(p,q,('BEZIER',1/3,1/3,1/3,1/3))
        elif p.interpolation!='BEZIER':
            raise ValueError('请先转换为线性或贝塞尔插值')
        direction=tangent_rate(keys[j],incoming)
        if continuous(keys[j]):keys[j].handle_left_type=keys[j].handle_right_type='FREE'
        speed_tangent(p,q,not incoming,influence/100,rate/unit,direction=direction)
        segments.add(seg)
    if not segments:return
    k=keys[j]
    # Where the value turns back only the speed can be shared, not the direction.
    turning=row.linked and row.incoming and (k.co.y-keys[j-1].co.y)*(keys[j+1].co.y-k.co.y)<0
    if turning:k.amplitude=CORNER
    elif k.amplitude==CORNER:k.amplitude=PLAIN_AMPLITUDE
    if row.linked and not turning:k.handle_left_type=k.handle_right_type='ALIGNED'
    update_graph_curve(fc,segments)
    fc.id_data.update_tag()


class PM_Velocity(bpy.types.Operator):
    bl_idname='pm.velocity'
    bl_label='PotatoKey'
    bl_options={'INTERNAL','UNDO'}
    token:StringProperty(options={'SKIP_SAVE'})
    rows:CollectionProperty(type=PM_VelocityRow,options={'SKIP_SAVE'})

    def invoke(self,ctx,event):
        try:
            self.rows.clear()
            self.orig=[]
            for fc,ch,(j,),data in velocity_jobs(ctx,self.token):
                keys=fc.keyframe_points
                unit=units(ctx.scene,ch)
                row=self.rows.add()
                row.name=native(describe_channel(ctx.scene.objects[ch[0]],fc)[0]) if ch[1]!='color' else native('不透明度')
                a,b=(side_values(keys,j,side,unit) for side in (True,False))
                if not (a or b):raise ValueError('孤立关键帧没有相邻曲线')
                if a:row.incoming,row.left=a
                if b:row.outgoing,row.right=b
                row.linked=bool(a and b and bound([(fc,j)]))
                self.orig.append(((row.incoming,row.left) if a else None,(row.outgoing,row.right) if b else None,row.linked))
            self.frame=data[j][0][0]
            self.unit_label=('%/s' if factor(*ch[1:])==100 else '°/s' if factor(*ch[1:])>1 else native('单位/秒'))
            return ctx.window_manager.invoke_props_dialog(self,width=425,title=native('关键帧速度')+'   ·   '+ch[0]+'   '+('%g f'%self.frame))
        except CHANNEL_ERRORS as err:
            self.report({'WARNING'},str(err))
            return {'CANCELLED'}

    def draw(self,ctx):
        layout=self.layout
        for row,(a,b,linked) in zip(self.rows,self.orig):
            box=layout.box()
            head=box.row()
            head.label(text=row.name+'   '+self.unit_label)
            if a and b:head.prop(row,'linked',text=native('连续速度（出速跟随入速）'))
            for side,exists in ((True,a),(False,b)):
                if not exists:continue
                line=box.row(align=True)
                field=line.row(align=True)
                field.enabled=side or not row.linked
                field.prop(row,'incoming' if side or row.linked else 'outgoing',text=native('入速度' if side else '出速度'))
                line.prop(row,'left' if side else 'right',text=native('影响力'))

    def execute(self,ctx):
        from . import runner
        try:
            jobs=velocity_jobs(ctx,self.token)
            if len(jobs)!=len(self.rows):raise ValueError('通道已变更')
            with ExitStack() as undo:
                for (fc,ch,(j,),data),before,row in zip(jobs,self.orig,self.rows):
                    undo.callback(mt.restore,fc,data)
                    write_speed(fc,j,before,row,units(ctx.scene,ch))
                undo.pop_all()
            refresh(ctx.scene)
            if runner:
                runner.speed_view=runner.value_view=None
                runner.redraw_views()
            return {'FINISHED'}
        except CHANNEL_ERRORS as err:
            self.report({'WARNING'},str(err))
            return {'CANCELLED'}


def open_velocity(view,ctx,meta=None):
    if meta:
        _,name,index,j,*_=meta
        fc=animated(ctx.scene.objects[name])[index]
        path,axis,t=fc.data_path,fc.array_index,fc.keyframe_points[j].co.x
    elif view.marked:
        name,path,axis,t=min(view.marked)
        if len({(n,p,f) for n,p,i,f in view.marked})>1:
            view.report({'INFO'},'请选择同一属性的一个关键帧')
            return
    else:return
    if vector_property(ctx.scene.objects[name],path,view.axes):axis=-1
    bpy.ops.pm.velocity('INVOKE_DEFAULT',token=json.dumps([name,path,axis,t]))

layer_clip=None
clip_kind=None
clip_time=None

def clipboard_targets(view,ctx,op):
    scene=ctx.scene
    if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.solo:
        raise ValueError('请停止播放、退出独显并回到物体模式')
    if op!='layers_paste':
        if not view.layers:raise ValueError('请先选择图层')
        selected=set(mt.selected(view,ctx))
        objects=[ctx.view_layer.objects[n] for n in view.filtered_layers if ctx.view_layer.objects[n] in selected]
        if len(objects)!=len(selected) or any(o.rigid_body for o in objects):
            raise ValueError('请排除隐藏行或刚体')
        if op=='layers_cut' and any(c not in selected for o in objects for c in o.children):
            raise ValueError('请同时选中子级再剪切')
        if op=='layers_cut' and (scene.camera in selected or any(m.camera in selected for m in scene.timeline_markers)):
            raise ValueError('请保留活动摄像机及标记绑定的摄像机')
        return objects
    if not layer_clip:raise ValueError('请先复制图层')

def potatodrop():
    """PotatoDrop's clipboard, when that add-on is on and recent enough to share it."""
    import sys
    bridge=getattr(sys.modules.get('potato_blender'),'clipboard_bridge',None)
    return bridge if hasattr(bridge,'paste_newer') else None

def mark_copy():
    """Remember the moment of a copy made here, so the last copy wins on paste."""
    global clip_time
    bridge=potatodrop()
    clip_time=bridge.sequence() if bridge else None

def paste_artwork(view,ctx):
    """Ctrl+V over the timeline takes artwork copied later in After Effects or Illustrator."""
    bridge=potatodrop()
    return bool(bridge) and bridge.paste_newer(ctx,clip_time,view.report)

def layer_clipboard(view,ctx,op):
    """Store an independent snapshot, never live RNA pointers across undo."""
    import tempfile
    import os
    global layer_clip,clip_kind
    scene=ctx.scene
    objects=clipboard_targets(view,ctx,op)
    if op!='layers_paste':
        selected=set(objects)
        tmp=tempfile.TemporaryDirectory(prefix='potato-motion-')
        path=os.path.join(tmp.name,'layers.blend')
        bpy.data.libraries.write(path,selected,path_remap='ABSOLUTE')
        names=[o.name for o in objects]
        with bpy.data.libraries.load(path) as (src,dst):
            src_names=set(src.objects)
            if not set(names)<=src_names:raise ValueError('图层复制失败')
        rows=[(o.name,o.parent.session_uid if o.parent and o.parent not in selected else None,
               o.matrix_world.copy(),o.name in view.opened,o.name in view.transform_closed,
               {p for n,p in view.axes if n==o.name}) for o in objects]
        from . import compositions as comps
        sources={o.name:comps.source(o).session_uid for o in objects if comps.source(o)}
        # Library append recursively duplicates external objects, including driver targets.
        external={ob.name:ob.session_uid for ob in bpy.data.objects if ob not in selected and ob.name in src_names}
        from . import folders
        layer_clip=(tmp,path,rows,sources,external,folders.blueprint(view,ctx))
        clip_kind='layers'
        mark_copy()
        bridge=potatodrop()
        if bridge and set(ctx.view_layer.objects.selected)==selected:
            # Not being able to share it must not undo the copy made here.
            try:bridge.layers_copied(ctx,op=='layers_copy')
            except (RuntimeError,ValueError,OSError):pass
        if op=='layers_cut':
            view.delete_layers(ctx)
            if any(n in scene.objects for n in names):raise ValueError('剪切未完成，已保留复制内容')
        return
    tmp,path,rows,sources,external,plans=layer_clip
    from . import compositions as comps
    collections={s.session_uid:comps.root(s) for s in bpy.data.scenes if s.session_uid in sources.values()}
    order=[o.name for o in mt.layer_order(scene.objects,scene)]
    at=next((i for i,n in enumerate(order) if n in view.layers),0)
    existing={o.session_uid:o for o in scene.objects}
    collection=ctx.view_layer.active_layer_collection.collection
    if not collection.is_editable or not ctx.view_layer.active_layer_collection.visible_get():
        collection=scene.collection
    if any(not collections.get(uid) or comps.contains(collections[uid],collection) for uid in sources.values()):
        raise ValueError('预合成来源丢失或循环嵌套')
    dependencies={o.session_uid:o for o in bpy.data.objects} if external else {}
    if any(uid not in dependencies for uid in external.values()):
        raise ValueError('外部引用已丢失，请连同依赖图层一起复制')
    before=set(bpy.data.user_map()) if external else None
    with bpy.data.libraries.load(path,link=False) as (src,dst):
        dst.objects=[row[0] for row in rows]+list(external)
    objects=dst.objects[:len(rows)]
    try:
        if external:
            for copied,uid in zip(dst.objects[len(rows):],external.values()):
                if copied and copied not in before:copied.user_remap(dependencies[uid])
            # Remove only unused dependencies appended by this paste.
            pending=set(bpy.data.user_map())-before-set(objects)
            while pending:
                dead={id for id in pending if not id.users and not id.library}
                if not dead:break
                pending-=dead
                bpy.data.batch_remove(ids=dead)
        if not all(objects):raise ValueError('图层粘贴失败')
        for ob,(name,parent,world,*_) in zip(objects,rows):
            if name in sources:ob.instance_collection=collections[sources[name]]
            if '_pm_layer_id' in ob:del ob['_pm_layer_id']
            if parent:
                inv=ob.matrix_parent_inverse.copy()
                ob.parent=existing.get(parent)
                if ob.parent:ob.matrix_parent_inverse=inv
                else:ob.matrix_world=world
            collection.objects.link(ob)
        ctx.view_layer.update()
        names=[ob.name for ob in objects]
        mt.store_order(scene,order[:at]+names+order[at:])
    except Exception:
        for ob in objects:
            if ob:bpy.data.objects.remove(ob,do_unlink=True)
        raise
    for ob,(_,_,_,opened,closed,axes) in zip(objects,rows):
        if opened:view.opened.add(ob.name)
        if closed:view.transform_closed.add(ob.name)
        view.axes.update((ob.name,p) for p in axes)
    from . import folders
    made=folders.rebuild(ctx,plans,dict(zip((row[0] for row in rows),names)),collection)
    view.search=''
    view.apply_layer_selection(ctx,names)
    folders.pick(view,made)
    view.reveal=not made
    bpy.ops.ed.undo_push(message='PotatoKey · '+native('粘贴图层'))
    view.redraw_views()

def duplicate(view,ctx,unpack=None):
    from . import matte
    if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.solo:
        raise ValueError('请停止播放、退出独显并回到物体模式')
    s=ctx.scene
    from . import folders
    plans=folders.blueprint(view,ctx) if not unpack else []
    if unpack:
        from mathutils import Matrix
        from . import curves
        from . import compositions as comps
        child=comps.source(unpack)
        if not child or unpack.pm_lock or len(unpack.users_scene)!=1 or len(unpack.users_collection)!=1 or not unpack.is_editable or unpack.override_library:
            raise ValueError('请先选择可编辑的预合成')
        if unpack.pm_span or unpack.hide_get() or unpack.hide_render or unpack.hide_viewport or unpack.color[3]!=1 or any(
                c.data_path=='color' for c in curves(unpack)) or (unpack.animation_data and any(
                c.data_path=='color' for c in unpack.animation_data.drivers)):
            raise ValueError('请先恢复预合成的可见性、不透明度和出入点')
        dest=unpack.users_collection[0]
        col=unpack.instance_collection
        originals=list(mt.layer_order(col.all_objects,child))
        if not dest.is_editable or any(o.parent and o.parent not in originals for o in originals):
            raise ValueError('预合成包含外部父级或只读集合')
        if any(c.hide_render or c.hide_viewport for c in [col,*col.children_recursive]):
            raise ValueError('请先恢复预合成内集合的可见性')
        offset=Matrix.Translation(-col.instance_offset)
        keep=bool(unpack.animation_data or unpack.constraints or unpack.parent or unpack.children or unpack.pm_tags or
                  unpack.users>1 or any(abs(v-w)>1e-6 for a,b in zip(unpack.matrix_world@offset,Matrix.Identity(4)) for v,w in zip(a,b)))
    else:
        selection=mt.selected(view,ctx)
        originals=[ob for ob in mt.layer_order(ctx.view_layer.objects) if ob in selection and ob.name in view.filtered_layers]
    if not originals:raise ValueError('请先选择图层')
    order=[ob.name for ob in mt.layer_order(s.objects,s)]
    visible=iter(o.name for o in mt.layer_order(ctx.view_layer.objects))
    order=[next(visible) if n in ctx.view_layer.objects else n for n in order]
    copies={}
    materials=[]
    actions=[]
    data=[]
    helpers=[]
    def rollback():
        for ob in copies.values():bpy.data.objects.remove(ob,do_unlink=True)
        for block in data:
            if not block.users:bpy.data.batch_remove(ids=[block])
        mt.discard(helpers,materials,actions)
    with ExitStack() as undo:
        undo.callback(rollback)
        for ob in originals:
            if ob.rigid_body or any(not c.is_editable for c in ob.users_collection):
                raise ValueError('请排除刚体或只读集合')
            new=copies[ob]=ob.copy()
            if '_pm_layer_id' in new:del new['_pm_layer_id']
            if ob.data:
                new.data=ob.data.copy()
                data.append(new.data)
            if unpack:dest.objects.link(new)
            else:
                for col in ob.users_collection:
                    if col==s.collection or col in s.collection.children_recursive:col.objects.link(new)
            if not new.users_collection:s.collection.objects.link(new)
        for ob,new in copies.items():
            mapping=dict(copies)
            owners=[new]
            if ob.data:
                mapping[ob.data]=new.data
                owners.append(new.data)
                for attr in ('shape_keys','node_tree'):
                    child=getattr(new.data,attr,None)
                    if child and child!=getattr(ob.data,attr,None):
                        mapping[getattr(ob.data,attr)]=child
                        owners.append(child)
            from .defaults import dash_modifier
            dash=dash_modifier(new)
            if dash and dash.node_group.get('_pm_flow'):
                dash.node_group=dash.node_group.copy()
                owners.append(dash.node_group)
                data.insert(0,dash.node_group)
            for slot in new.material_slots:
                mat=slot.material
                if not mat:continue
                if mat not in mapping:
                    inst=mapping[mat]=mat.copy()
                    materials.append(inst)
                    owners.append(inst)
                    if inst.node_tree:
                        owners.append(inst.node_tree)
                        mapping[mat.node_tree]=inst.node_tree
                slot.material=mapping[mat]
            if ob.parent in copies:
                new.parent=copies[ob.parent]
                new.matrix_parent_inverse=ob.matrix_parent_inverse.copy()
            elif unpack and keep:
                new.parent=unpack
                new.matrix_parent_inverse=offset
            for constraint in new.constraints:
                if getattr(constraint,'target',None) in copies:constraint.target=copies[constraint.target]
            mod=matte.modifier(new)
            if mod and mod.object in copies:mod.object=copies[mod.object]
            for owner in owners:
                ad=owner.animation_data
                if not ad:continue
                if ad.nla_tracks:raise ValueError('暂不支持复制 NLA 叠加动画')
                mt.private_action(owner,actions)
                for fc in ad.drivers:
                    for var in fc.driver.variables:
                        for target in var.targets:
                            ref=target.id
                            if ref in mapping:target.id=mapping[ref]
                            elif ref and fx.tag(fc) and ref.get('_pm_sampler')==fx.tag(fc):
                                sample=ref.copy()
                                helpers.append(sample)
                                sample.use_fake_user=True
                                target.id=sample
        if unpack:
            index=order.index(unpack.name)
            order[index:index+int(not keep)]=[o.name for o in copies.values()]
        else:
            for ob,new in copies.items():order.insert(order.index(ob.name),new.name)
        mt.store_order(s,order)
        from . import path_keys
        for new in copies.values():path_keys.own(new)
        ctx.view_layer.update()
        undo.pop_all()
    if unpack:
        if keep:
            unpack.instance_type='NONE'
            unpack.instance_collection=None
        else:bpy.data.objects.remove(unpack,do_unlink=True)
        ctx.view_layer.update()
    for ob,new in copies.items():
        if ob.name in view.opened:view.opened.add(new.name)
        if ob.name in view.transform_closed:view.transform_closed.add(new.name)
        if ob.name in view.extra:view.extra.add(new.name)
        view.axes.update((new.name,p) for n,p in tuple(view.axes) if n==ob.name)
    made=folders.rebuild(ctx,plans,{o.name:c.name for o,c in copies.items()})
    view.apply_layer_selection(ctx,[o.name for o in copies.values()])
    folders.pick(view,made)
    view.reveal=not made
    bpy.ops.ed.undo_push(message='PotatoKey · '+native('解除预合成' if unpack else '原位复制图层'))
    view.redraw_views()


def blur_layer(ob):
    return ob is not None and ob.type in {'MESH','CURVE','FONT','SURFACE','META','CURVES','POINTCLOUD','VOLUME'} and hasattr(ob,'cycles')

def blur_editable(ob):
    return blur_layer(ob) and ob.is_editable and not ob.pm_lock and not ob.cycles.is_property_readonly('use_motion_blur')

class SwitchStroke:
    """Paint a single target state, including rows skipped by fast mouse events."""
    def __init__(self,view,ctx,kind,name,y):
        self.kind=kind
        self.last=y
        self.old={}
        self.solo=set(view.solo)
        # Folder rows carry a number, layer rows a name.
        self.rows=[(b,b+h,arg[1]) for _,b,_,h,arg in view.hit if arg[0] in (kind,'folder_'+kind)]
        self.done=set()
        if isinstance(name,str):
            self.want=not self.get(ctx.scene.objects[name])
            self.visit(view,ctx,view.targets(ctx,name))
            return
        from . import folders
        node=next(n for n in folders.current(view,ctx).walk() if n.uid==name)
        picks=folders.chosen(view,ctx)
        if kind=='eye':self.want=not node.layer.hide_viewport
        else:
            states=[self.get(ob) for ob in node.members() if kind=='solo' or ob.is_editable]
            self.want=not (states and all(states))
        self.visit(view,ctx,[f.uid for f in picks] if any(f.uid==name for f in picks) else [name])

    def get(self,ob):
        if self.kind=='solo':return ob.session_uid in self.solo
        if self.kind=='blur':return ob.cycles.use_motion_blur
        if self.kind=='eye':return ob.hide_get()
        return ob.pm_shy if self.kind=='shy' else ob.pm_lock

    def visit(self,view,ctx,names,cancel=False):
        chosen=set(view.solo)
        names=self.expand(view,ctx,names,cancel)
        for name in names:
            ob=ctx.view_layer.objects.get(name)
            if not ob or not cancel and name in self.old:continue
            if self.kind in ('lock','shy') and not ob.is_editable:continue
            if self.kind=='blur' and not cancel and not blur_editable(ob):continue
            if not cancel:self.old[name]=self.get(ob)
            value=self.old[name] if cancel else self.want
            if self.kind=='solo':
                (chosen.add if value else chosen.discard)(ob.session_uid)
            elif self.kind=='eye':ob.hide_set(value)
            elif self.kind=='blur':ob.cycles.use_motion_blur=value
            elif self.kind=='lock':ob.pm_lock=value
            else:ob.pm_shy=value
        if self.kind=='solo' and chosen!=view.solo:view.apply_solo(ctx,chosen)
        view.native_selection=view.selection_state(ctx)
        view.redraw_views()

    def expand(self,view,ctx,names,cancel):
        """Names behind folder rows. A folder's eye is a switch of its own."""
        uids=[n for n in names if not isinstance(n,str)]
        if not uids:return names
        from . import folders
        nodes={n.uid:n for n in folders.current(view,ctx).walk() if not n.ob}
        out=[n for n in names if isinstance(n,str)]
        for uid in uids:
            node=nodes.get(uid)
            if not node or node.layer.exclude or not cancel and uid in self.done:continue
            self.done.add(uid)
            if self.kind!='eye':
                out+=node.names()
                continue
            if not cancel:self.old[uid]=node.layer.hide_viewport
            node.layer.hide_viewport=self.old[uid] if cancel else self.want
        return out

    def move(self,view,ctx,y):
        low,high=sorted((self.last,y))
        self.last=y
        names=[n for a,b,n in self.rows if low<b and high>=a and n not in self.old and n not in self.done]
        if names:self.visit(view,ctx,names)

    def finish(self,view,ctx,cancel):
        if cancel:self.visit(view,ctx,list(self.old),True)
        if self.kind=='eye' and not view.picked and not view.marked and set(view.layers).intersection(self.old):
            view.apply_layer_selection(ctx,list(view.layers))
        if not cancel:
            if self.kind=='shy' and view.hide_shy:view.filter_shy(ctx)
            if self.kind!='solo' and any(v!=self.want for v in self.old.values()):
                bpy.ops.ed.undo_push(message='PotatoKey · '+native('开关'))
        view.native_selection=view.selection_state(ctx)


def changed(ob,path,i):
    if path=='color':return ob.color[3]!=1
    defaults=ob.bl_rna.properties[path].default_array
    return abs(getattr(ob,path)[i]-defaults[i])>1e-6


def special_rows(view,ob,mode,selection):
    tracks=animated(ob)
    keyed={(c.data_path,c.array_index) for c in tracks}
    rows=set()
    for _,p,label,axes in layer_props(ob,tracks,view.full_lights):
        for i in ([3] if p=='color' else range(len(axes))):
            if mode=='SS':
                if (ob.name,p,i) in selection or (ob.name,p,-1) in selection:rows.add((p,i))
            elif mode in ('UU','EE'):
                if fx.state(ob,p,i) or mode=='UU' and ((p,i) in keyed or changed(ob,p,i)):
                    rows.add((p,i))
    for sources in additional_groups(ob,tracks).values():
        for channels in sources.values():
            for _,c in channels:
                p,i=c.data_path,c.array_index
                owner,path=(c.owner,c.curve.data_path) if isinstance(c,RelatedCurve) else (ob,p)
                if (mode in ('UU','E') or mode=='EE' and fx.state(owner,path,i)
                        or mode=='SS' and (ob.name,p,i) in selection):rows.add((p,i))
    from . import effects,text_anim
    return frozenset(rows|{('#',mode)}) if rows or mode=='E' and (effects.listing(ob) or text_anim.modifier(ob)) else None


def reveal_expressions(view,ctx,matches):
    from .inline import Editor
    for name,matched in matches.items():
        ob=ctx.scene.objects[name]
        labels={p:label for p,label,_ in props(ob)}
        extra={(fc.data_path,fc.array_index):fc for fc in animated(ob)}
        for p in sorted({p for p,i in matched if p!='#'}):
            indices=sorted(i for path,i in matched if path==p)
            parts=[]
            for i in indices:
                fc=extra.get((p,i))
                source=fx.state(fc.owner,fc.curve.data_path,i) if isinstance(fc,RelatedCurve) else fx.state(ob,p,i)
                text=fx.metadata(source).get('source')
                if text:parts.append((i,text))
            if not parts:continue
            if p in labels and (name,p) not in view.axes and len(parts)>1:
                if len({text for _,text in parts})>1:continue
                if len(parts)==len(getattr(ob,p)):parts=[(-1,parts[0][1])]
                else:continue
            for i,text in parts:
                token=(name,p,i)
                if any(ed.matches(token) or ed.token[:2]==token[:2] and (i==-1 or ed.token[2]==-1)
                       for ed in view.editors.values()):continue
                label=labels.get(p) or describe_channel(ob,extra[p,i])[0]
                if p in labels and i>=0 and p!='color':label+=' '+'XYZW'[i]
                ed=Editor(token,label,text)
                ed.focus=ed.reveal=False
                view.editors[token]=ed
                view.folded_expr.discard(token)


def isolate(view,ctx,mode):
    selection=set(view.picked)|{k[:3] for k in view.marked}
    names={n for n,p,i in selection} or set(view.layers)
    if mode=='SS' and not selection:
        view.report({'INFO'},'请先选中属性或关键帧')
        return
    visible=set(view.filtered_layers)
    scope=visible if mode=='SS' or not names else visible & names
    filters={n:special_rows(view,ctx.scene.objects[n],mode,selection) for n in scope}
    matches={n:v for n,v in filters.items() if v}
    if not matches:
        view.area.tag_redraw()
        view.report({'INFO'},'没有匹配的属性')
        return
    close=all(n in view.opened and view.filt.get(n)==f for n,f in matches.items())
    view.opened.difference_update(scope)
    for n in scope:view.filt.pop(n,None)
    if not close:
        view.sections_closed={k for k in view.sections_closed if k[0] not in matches}
        view.opened.update(matches)
        view.filt.update(matches)
        if mode=='EE' and not view.mode:reveal_expressions(view,ctx,matches)
    if mode!='SS':
        view.clear_curves()
        if names:view.layers=[n for n in view.filtered_layers if n in names]
    view.scroll=0 if not names else view.scroll
    view.reveal=bool(names and view.obj in matches)
    view.redraw_views()


def shortcut(view,ctx,event):
    key=event.type
    if event.is_repeat:return
    now=time.monotonic()
    last=getattr(view,'last_filter',None)
    view.last_filter=None
    if last and last[0]==key and now-last[1]<=max(.42,ctx.preferences.inputs.mouse_double_click_time*.001):
        for field,value in last[2].items():setattr(view,field,value)
        isolate(view,ctx,key*2)
        return
    fields='opened filt layers picked marked prop axis obj key idx graph_scope sections_closed scroll reveal range_anchor key_anchor'.split()
    state={}
    for f in fields:
        value=getattr(view,f,None)
        state[f]=value.copy() if isinstance(value,(set,list,dict)) else value
    view.last_filter=(key,now,state)
    if key=='U':view.toggle_animated(ctx)
    elif key=='S':view.shortcut_properties(ctx,event)
    else:isolate(view,ctx,'E')


def key_options(layout,target=None):
    layout.operator('pm.command',text='关键帧速度…').cmd='velocity:'+json.dumps(target) if target else 'velocity'
    alignment_options(layout)
    layout.separator()

def alignment_options(layout):
    for cmd,label in [('playhead','对齐到播放头'),('first','对齐到最早帧'),('last','对齐到最晚帧'),('spread','均匀分布')]:
        layout.operator('pm.command',text=label).cmd='align:'+cmd


def command(view,ctx,op):
    try:
        if op=='duplicate':duplicate(view,ctx)
        elif op=='velocity':open_velocity(view,ctx)
        elif op.startswith('velocity:'):open_velocity(view,ctx,json.loads(op[9:]))
        elif op.startswith('align:'):align(view,ctx,op[6:])
    except CHANNEL_ERRORS as err:view.report({'WARNING'},str(err))

