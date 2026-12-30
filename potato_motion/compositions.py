"""Native scene navigation and editable, linked 3D precompositions."""
import bpy, json
from contextlib import ExitStack
from mathutils import Vector
from bpy.props import StringProperty, IntProperty, FloatProperty, BoolProperty

ROOT='_potato_motion_contents'
TAG='_potato_motion_comp'
FADE='_pm_instance_fade'


def fade_group(undo):
    # One reusable surface wrapper. The material has no pointer or driver
    # targeting any particular instance, including when two layers share it.
    group=next((g for g in bpy.data.node_groups if g.get(FADE)==1 and g.type=='SHADER'),None)
    if group:return group
    group=bpy.data.node_groups.new('PM · 预合成不透明度','ShaderNodeTree')
    undo.callback(bpy.data.node_groups.remove,group)
    group[FADE]=1
    for direction in ('INPUT','OUTPUT'):
        group.interface.new_socket(name='Surface',in_out=direction,socket_type='NodeSocketShader')
    def node(kind,x,y):
        n=group.nodes.new(kind)
        n.location=(x,y)
        return n
    def attribute(name,y):
        n=node('ShaderNodeAttribute',-880,y)
        n.attribute_type='INSTANCER'
        n.attribute_name=name
        return n
    seed=attribute(FADE,140).outputs['Fac']
    alpha=attribute('color',-170).outputs['Alpha']
    # Use the same coverage sample for all surfaces on one camera ray.
    # Independent transparent mixes would make two 50% surfaces 75% opaque.
    uv=node('ShaderNodeTexCoord',-880,530)
    shift=node('ShaderNodeVectorMath',-640,510)
    shift.operation='ADD'
    noise=node('ShaderNodeTexWhiteNoise',-425,510)
    noise.noise_dimensions='2D'
    test=node('ShaderNodeMath',-210,360)
    test.operation='GREATER_THAN'
    gate=node('ShaderNodeMath',0,315)
    gate.operation='MULTIPLY'
    gate.use_clamp=True
    original=node('NodeGroupInput',0,40)
    transparent=node('ShaderNodeBsdfTransparent',0,-95)
    mix=node('ShaderNodeMixShader',230,175)
    out=node('NodeGroupOutput',460,175)
    # An absent seed is zero in the source scene and on ordinary objects.
    for src,dst in ((uv.outputs['Window'],shift.inputs[0]),(seed,shift.inputs[1]),
                    (shift.outputs[0],noise.inputs[0]),(noise.outputs[0],test.inputs[0]),
                    (alpha,test.inputs[1]),(test.outputs[0],gate.inputs[0]),(seed,gate.inputs[1]),
                    (gate.outputs[0],mix.inputs[0]),(original.outputs[0],mix.inputs[1]),
                    (transparent.outputs[0],mix.inputs[2]),(mix.outputs[0],out.inputs[0])):
        group.links.new(src,dst)
    return group


def wrap_surface(mat,undo):
    tree=mat.node_tree
    outputs=[n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output] if tree else []
    if not outputs or any(not n.inputs['Surface'].is_linked or n.inputs['Volume'].is_linked for n in outputs):
        raise ValueError('预合成不透明度需要表面材质：'+mat.name)
    for out in outputs:
        socket=out.inputs['Surface']
        original=socket.links[0].from_socket
        upstream=original.node
        if upstream.name=='PM · Alpha' and upstream.type=='MIX_SHADER' and upstream.inputs[2].is_linked:
            upstream=upstream.inputs[2].links[0].from_node
        if upstream.get(FADE):continue
        if not mat.is_editable or mat.library:raise ValueError('请先本地化材质：'+mat.name)
        group=fade_group(undo)
        active=tree.nodes.active
        n=tree.nodes.new('ShaderNodeGroup')
        undo.callback(restore_surface,tree,n,out,out.location.x,original,socket)
        n.node_tree=group
        n[FADE]=True
        n.name='PM · 预合成不透明度'
        n.parent=out.parent
        n.location=out.location.copy()
        n.width=195
        n.select=False
        tree.nodes.active=active
        out.location.x+=235
        tree.links.new(original,n.inputs[0])
        tree.links.new(n.outputs[0],socket)


def restore_surface(tree,node,out,x,original,socket):
    tree.nodes.remove(node)
    out.location.x=x
    if not socket.is_linked:tree.links.new(original,socket)


def surfaces(collection):
    pending=[collection]
    seen=set()
    while pending:
        col=pending.pop()
        if col in seen:continue
        seen.add(col)
        for child in col.all_objects:
            if child.instance_type=='COLLECTION' and child.instance_collection:
                pending.append(child.instance_collection)
            elif child.type in {'MESH','CURVE','FONT','SURFACE','META','CURVES','POINTCLOUD'}:
                yield child


def opacity(layer):
    # Return a rollback function for the first live scrub / failed expression.
    # No per-frame work or duplication of actions, objects or animated materials.
    with ExitStack() as undo:
        done=set()
        default=None
        for child in surfaces(layer.instance_collection):
            for slot in list(child.material_slots) or [None]:
                mat=slot.material if slot else None
                if not mat:
                    if not child.is_editable or not child.data.is_editable or child.library or child.data.library:
                        raise ValueError('请先为链接对象指定材质：'+child.name)
                    if default is None:
                        default=bpy.data.materials.new('PM · 预合成默认表面')
                        undo.callback(bpy.data.materials.remove,default)
                        default.use_nodes=True
                    mat=default
                    if slot:
                        slot.material=mat
                        undo.callback(setattr,slot,'material',None)
                    else:
                        child.data.materials.append(mat)
                        # pop(0) leaves a stale object slot on unlinked instances.
                        undo.callback(clear_default,child.data,mat)
                if mat in done:continue
                wrap_surface(mat,undo)
                done.add(mat)
        if not done:raise ValueError('预合成内没有可控制不透明度的表面')
        if FADE not in layer:
            layer[FADE]=1.0+(layer.session_uid%65521)/65521
            undo.callback(layer.__delitem__,FADE)
        return undo.pop_all().close


def clear_default(data,mat):
    if len(data.materials)==1 and data.materials[0]==mat:
        data.materials.clear()


def sync_opacity():
    # Scene changes can be noticed inside a draw callback. Wait until writes
    # are legal, then include surfaces created while editing the child scene.
    from . import runner
    if not runner or bpy.context.scene.session_uid!=runner.scene_id:return
    if bpy.context.window_manager.is_interface_locked:return .25
    seen=set()
    for obj in bpy.context.scene.objects:
        if FADE not in obj or not is_layer(obj) or obj.instance_collection in seen:continue
        seen.add(obj.instance_collection)
        try:opacity(obj)
        except (ValueError,RuntimeError) as ex:runner.report({'WARNING'},str(ex))


def root(scene):
    col=scene.get(ROOT)
    if isinstance(col,bpy.types.Collection) and scene.collection.children.get(col.name)==col:
        return col


def is_layer(obj):
    return bool(obj and obj.instance_type=='COLLECTION' and obj.instance_collection
                and obj.instance_collection.get(TAG))


def source(obj):
    if is_layer(obj):
        return next((s for s in bpy.data.scenes if root(s)==obj.instance_collection),None)


def parents(scene):
    col=root(scene)
    if not col:return []
    instances=[o for o in bpy.data.objects if o.instance_type=='COLLECTION' and o.instance_collection==col]
    return [s for s in bpy.data.scenes if s!=scene and any(s.objects.get(o.name)==o for o in instances)]


def contains(col,other):
    pending=[col]
    visited=set()
    while pending:
        current=pending.pop()
        if current==other:return True
        if current in visited:continue
        visited.add(current)
        pending.extend(current.children)
        pending.extend(o.instance_collection for o in current.objects
                       if o.instance_type=='COLLECTION' and o.instance_collection)
    return False


def preflight(ctx,objects):
    scene=ctx.scene
    if not objects:raise ValueError('请先选择要预合成的图层')
    if scene.camera in objects:raise ValueError('请取消选择当前场景的活动摄像机')
    if any(m.camera in objects for m in scene.timeline_markers):
        raise ValueError('请保留时间标记绑定的摄像机')
    if any(o.pm_lock or not o.is_editable or o.library or o.override_library for o in objects):
        raise ValueError('请先解锁图层或将链接对象本地化')
    if any(o.hide_get() for o in objects):
        raise ValueError('请先显示隐藏的图层，避免改变可见性')
    if any(len(o.users_scene)!=1 or len(o.users_collection)!=1 for o in objects):
        raise ValueError('多场景或多集合共用的图层请先单独处理')
    owners={o:o.users_collection[0] for o in ctx.view_layer.objects if o in objects}
    used={ob.instance_collection for ob in bpy.data.objects if ob.instance_type=='COLLECTION'}
    for col in set(owners.values()):
        if not col.is_editable or col.library or col.override_library:
            raise ValueError('不能移动链接集合中的对象')
        if col!=root(scene) and col in used:
            raise ValueError('原集合正被其他实例引用，请先单独处理')
        if col.hide_render or col.hide_viewport:
            raise ValueError('请先启用来源集合的显示和渲染')
    return owners


def new_scene(parent,name,group=None):
    scene=bpy.data.scenes.new(name)
    col=group
    try:
        col=col or bpy.data.collections.new(scene.name)
        col[TAG]=True
        scene.collection.children.link(col)
        scene[ROOT]=col
        scene.world=parent.world
        workarea.set_comp(scene,*workarea.comp(parent))
        for key in ('engine','resolution_x','resolution_y','resolution_percentage','pixel_aspect_x',
                    'pixel_aspect_y','fps','fps_base','film_transparent'):
            setattr(scene.render,key,getattr(parent.render,key))
        scene.frame_set(parent.frame_current,subframe=parent.frame_subframe)
        layer=scene.view_layers[0]
        layer.active_layer_collection=layer.layer_collection.children[col.name]
        return scene
    except Exception:
        bpy.data.scenes.remove(scene)
        if group and TAG in group:del group[TAG]
        elif col and not group:bpy.data.collections.remove(col)
        raise


def instance(scene,destination):
    col=root(scene)
    if not col or contains(col,destination):raise ValueError('无法创建循环嵌套的合成')
    ob=bpy.data.objects.new(scene.name,None)
    try:
        ob.instance_type='COLLECTION'
        ob.instance_collection=col
        ob.location=col.instance_offset
        ob.empty_display_size=.45
        ob.pm_label=20
        destination.objects.link(ob)
        return ob
    except Exception:
        bpy.data.objects.remove(ob,do_unlink=True)
        raise


def whole_folders(ctx,objects):
    """Outermost groups selected with everything in them.

    The collection everything lies in only counts when its own row was selected."""
    from . import folders,runner
    found,inside=[],set()
    tree=folders.display(ctx)
    base=folders.home(ctx,tree)
    picks=runner.folder_picks if runner else ()
    for node in tree.walk():
        if node.ob or not node.uid or node.uid in inside or node.col==root(ctx.scene) or node is base and node.uid not in picks:continue
        members=set(node.col.all_objects)
        if members and members<=objects:
            found.append(node)
            inside.update(n.uid for n in node.walk())
    return found


def create(ctx,name,objects):
    # Link the original IDs first. No transform, action, parent or key is rebuilt.
    # Parents may stay on the other side: Blender evaluates them for both scenes.
    from . import folders
    owners=preflight(ctx,objects) if objects is not None else {}
    groups=whole_folders(ctx,objects) if owners else []
    for node in groups:check_group(ctx,node)
    if len(groups)==1 and set(groups[0].col.all_objects)==objects:
        ob=from_group(ctx,groups[0],name)
        return source(ob),ob
    packed={o for node in groups for o in node.col.all_objects}
    owners={o:c for o,c in owners.items() if o not in packed}
    homes={node.col:node.home for node in groups}
    if owners or groups:folders.custom(ctx.scene)
    before=folders.display(ctx)
    sequence=[n.uid for n in before.walk()]
    taken={o.session_uid for o in owners}|{node.uid for node in groups}
    parent=ctx.scene
    scene=new_scene(parent,name)
    ob=None
    try:
        if objects is None:return scene,None
        col=root(scene)
        destinations={*owners.values(),*homes.values()}
        dest=next(iter(destinations)) if len(destinations)==1 else root(parent) or parent.collection
        col.instance_offset=sum((o.matrix_world.translation for o in objects),Vector())/len(objects)
        for item in owners:col.objects.link(item)
        for group in homes:col.children.link(group)
        ob=instance(scene,dest)
        for item,old in owners.items():old.objects.unlink(item)
        for group,old in homes.items():old.children.unlink(group)
        ctx.view_layer.update()
        folders.permute(scene,sequence)
        level=next((n for n in before.walk() if not n.ob and n.col==dest),None)
        # The composition takes the place of the topmost layer it replaces.
        uids=[k.uid for k in level.kids] if level else []
        first=next((u for u in uids if u in taken),None)
        folders.permute(ctx.scene,[ob.session_uid if u==first else u for u in uids if u==first or u not in taken])
        return scene,ob
    except Exception:
        for item,old in owners.items():
            if item.name not in old.objects:old.objects.link(item)
        for group,old in homes.items():
            if group.name not in old.children:old.children.link(group)
        if ob:bpy.data.objects.remove(ob,do_unlink=True)
        bpy.data.scenes.remove(scene)
        bpy.data.collections.remove(col)
        raise


def check_group(ctx,folder):
    """Refuse only what an instanced collection would show differently."""
    from . import folders
    scene,col=ctx.scene,folder.col
    folders.check_sole(folder)
    inside=set(col.all_objects)
    if not inside:raise ValueError('分组里没有图层')
    if scene.camera in inside or any(m.camera in inside for m in scene.timeline_markers):
        raise ValueError('分组里有正在使用的摄像机，请先移出')
    pending=[folder.layer]
    while pending:
        layer=pending.pop()
        if layer.exclude or layer.hide_viewport or layer.holdout or layer.indirect_only:
            raise ValueError('请先显示分组和里面的小组')
        pending.extend(layer.children)
    if col.hide_render or col.hide_viewport:raise ValueError('请先启用来源集合的显示和渲染')
    if any(o.hide_get() for o in inside):raise ValueError('请先显示隐藏的图层，避免改变可见性')
    own={col,*col.children_recursive}
    if any(len(o.users_scene)!=1 or not own.issuperset(o.users_collection) for o in inside):
        raise ValueError('多场景或多集合共用的图层请先单独处理')
    if any(o.rigid_body for o in inside):raise ValueError('请先移出刚体图层')


def from_group(ctx,folder,name=None):
    """Hand the collection itself to a new scene. Parents, keys and subgroups are untouched.

    Layers may keep a parent outside: Blender still evaluates it for both scenes."""
    from . import folders
    check_group(ctx,folder)
    folders.custom(ctx.scene)
    col,home=folder.col,folder.home
    uids=[k.uid for k in folder.folder.kids]
    objects=list(col.all_objects)
    offset=col.instance_offset.copy()
    title=col.name
    if name:col.name=name
    ob=scene=None
    try:
        col.instance_offset=sum((o.matrix_world.translation for o in objects),Vector())/len(objects)
        scene=new_scene(ctx.scene,col.name,col)
        ob=instance(scene,home)
        home.children.unlink(col)
    except Exception:
        if ob:bpy.data.objects.remove(ob,do_unlink=True)
        if scene and scene.name in bpy.data.scenes:bpy.data.scenes.remove(scene)
        if TAG in col:del col[TAG]
        col.instance_offset=offset
        col.name=title
        raise
    carry_tags(col,ob)
    ctx.view_layer.update()
    folders.permute(ctx.scene,[ob.session_uid if u==folder.uid else u for u in uids])
    return ob


def check_restore(ob):
    child=source(ob)
    if not child:raise ValueError('请选择预合成')
    col=ob.instance_collection
    if ob.pm_lock or len(ob.users_scene)!=1 or len(ob.users_collection)!=1 or not ob.is_editable:
        raise ValueError('请先选择可编辑的预合成')
    if sum(o.instance_collection==col for o in bpy.data.objects if o.instance_type=='COLLECTION')>1:
        raise ValueError('这个合成还有别处在用，请改用解除预合成')
    if child.collection.objects or len(child.collection.children)!=1:
        raise ValueError('合成里有主集合以外的内容，请先整理')
    if child.timeline_markers:raise ValueError('合成里的时间标记会丢失，请先处理')
    moved=ob.matrix_world.copy()
    moved.translation-=col.instance_offset
    if (ob.parent or ob.children or ob.constraints or ob.animation_data or ob.pm_span or ob.hide_get() or ob.hide_viewport
            or ob.hide_render or abs(ob.color[3]-1)>1e-6 or any(abs(v-(i==j))>1e-5 for i,r in enumerate(moved) for j,v in enumerate(r))):
        raise ValueError('合成图层有自己的变换或动画，请改用解除预合成')


def to_group(ctx,ob):
    from . import folders
    check_restore(ob)
    folders.custom(ctx.scene)
    child,col,home=source(ob),ob.instance_collection,ob.users_collection[0]
    folders.writable(home)
    node=folders.find(ctx,ob.session_uid)
    uids=[col.session_uid if k is node else k.uid for k in (node.above or node.folder).kids]
    carry_tags(ob,col)
    bpy.data.objects.remove(ob,do_unlink=True)
    home.children.link(col)
    del col[TAG]
    col.instance_offset=(0,0,0)
    bpy.data.scenes.remove(child)
    ctx.view_layer.update()
    folders.permute(ctx.scene,uids)
    return col


def navigate(view,ctx,target,follow=False):
    if not target or target==ctx.scene:return
    if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.drag:
        raise ValueError('请停止播放并回到物体模式')
    if view.editor and view.editor.focus and not view.editor.apply(view,ctx):
        raise ValueError('请先修正表达式')
    view.end_solo()
    old=ctx.scene
    if follow:
        target.frame_set(old.frame_current,subframe=old.frame_subframe)
    ctx.window.scene=target
    view.redraw_views()


def previous(view,scene):
    options=parents(scene)
    uid=view.comp_from.get(scene.session_uid)
    return next((s for s in options if s.session_uid==uid),options[0] if options else None)


def children(scene):
    return list(dict.fromkeys(s for ob in scene.objects if (s:=source(ob))))


def history(view,scene):
    # Include siblings and deeper ancestors, not unrelated native scenes.
    pending=[scene]
    seen=set()
    while pending:
        current=pending.pop()
        if current in seen:continue
        seen.add(current)
        pending.extend(parents(current))
        pending.extend(children(current))
    by_id={s.session_uid:s for s in seen if s!=scene}
    return next((by_id[k] for k in reversed(view.comp_history) if k in by_id),None)


def hierarchy(menu,ctx):
    s=ctx.scene
    up,down=parents(s),children(s)
    for label,items in (('上级合成',up),('当前合成',[s]),('下级合成',down)):
        if not items:continue
        menu.layout.label(text=label)
        for scene in items:
            icon='CHECKMARK' if scene==s else 'NONE'
            menu.layout.operator('pm.command',text=scene.name,icon=icon).cmd='comp:jump:'+scene.name


def shortcut(e):
    ctrl=e.ctrl or e.oskey
    if e.alt:return
    if ctrl:
        if e.shift:return {'C':'pack','X':'trim'}.get(e.type)
        return {'N':'new','K':'settings'}.get(e.type)
    if e.shift:return {'ESC':'recent','COMMA':'prev','PERIOD':'next'}.get(e.type)
    if e.type=='TAB':return 'tree'


from . import language, timing, workarea

class PM_Composition(bpy.types.Operator):
    bl_idname='pm.composition'
    bl_label='合成'
    bl_options={'UNDO'}
    kind:StringProperty(options={'SKIP_SAVE'})
    title:StringProperty(name='名称',maxlen=63,options={'SKIP_SAVE'})
    layers:StringProperty(options={'SKIP_SAVE'})
    origin:StringProperty(options={'SKIP_SAVE'})
    width:IntProperty(name='宽度',min=4,max=65536)
    height:IntProperty(name='高度',min=4,max=65536)
    fps:FloatProperty(name='帧率',min=1,max=32767,precision=3)
    start:IntProperty(name='开始帧',min=0,max=1048574)
    end:IntProperty(name='结束帧',min=0,max=1048574)
    keep:BoolProperty(name='保持动画时长',default=True,options={'SKIP_SAVE'},
        description='改帧率时按比例移动关键帧、标记和范围，快慢不变')
    agree:BoolProperty(name='同意一起修改',options={'SKIP_SAVE'})
    resume:BoolProperty(options={'SKIP_SAVE','HIDDEN'})
    plan=None  # Looked up once per dialog, when the rate first changes.

    def retiming(self,s):
        return self.kind=='settings' and abs(self.fps-timing.rate(s))>.0001

    def invoke(self,ctx,event):
        from . import runner
        title='预合成' if self.kind=='pack' else '新建合成'
        self.origin=str(ctx.scene.session_uid)
        if self.kind in ('new','settings','trim'):
            s=ctx.scene
            PM_Composition.plan=None
            if not self.resume:
                self.title='合成' if self.kind=='new' else s.name
                self.width,self.height=s.render.resolution_x,s.render.resolution_y
                self.start,self.end=workarea.comp(s)
                self.fps=s.render.fps/s.render.fps_base
                from . import layout_setting
                self.keep=layout_setting(ctx.preferences,'keep_timing')
            if self.kind=='trim':
                if not s.use_preview_range:
                    self.report({'WARNING'},'请先设置有效的预览工作区')
                    return {'CANCELLED'}
                self.start,self.end=s.frame_preview_start,s.frame_preview_end
            return ctx.window_manager.invoke_props_dialog(self,width=315,
                title=language.native({'new':'新建合成','settings':'合成设置','trim':'合成范围裁到工作区'}[self.kind]),
                confirm_text=language.native('创建' if self.kind=='new' else '确定'))
        if self.kind=='pack':
            names=runner.layers or [o.name for o in ctx.selected_objects] or ([runner.obj] if runner.obj else [])
            if not names:
                self.report({'WARNING'},'请先选择图层')
                return {'CANCELLED'}
            self.layers=json.dumps(names)
            chosen={ctx.view_layer.objects.get(n) for n in names}
            group=whole_folders(ctx,chosen)
            if not self.title and len(group)==1 and set(group[0].col.all_objects)==chosen:self.title=group[0].name
        self.title=self.title or ('预合成' if self.kind=='pack' else '合成')
        return ctx.window_manager.invoke_props_dialog(self,width=310,title=language.native(title),confirm_text=language.native('创建'))

    def draw(self,ctx):
        if self.kind=='trim':
            message=f'场景范围设为 {self.start} 至 {self.end} 帧，保留范围外关键帧'
            if language.current(ctx)=='EN':message=f'Frames {self.start} to {self.end}. Preserve keys outside range.'
            self.layout.label(text=language.native(message))
            return
        self.layout.activate_init=True
        self.layout.prop(self,'title',text=language.native('名称'))
        if self.kind in ('new','settings'):
            row=self.layout.row(align=True)
            row.prop(self,'width',text=language.native('宽度'))
            row.prop(self,'height',text=language.native('高度'))
            self.layout.prop(self,'fps',text=language.native('帧率'))
            if self.kind=='settings':self.layout.prop(self,'keep',text=language.native('保持动画时长'))
            row=self.layout.row(align=True)
            row.prop(self,'start',text=language.native('开始帧'))
            row.prop(self,'end',text=language.native('结束帧'))
            if self.kind=='settings':self.outcome(ctx)
        elif self.kind=='pack':
            count=len(json.loads(self.layers))
            message=f'将 {count} 个图层移入新场景，在原处保留集合实例'
            if language.current(ctx)=='EN':message=f'Move {count} layers to a new scene and keep an instance here.'
            self.layout.label(text=language.native(message))

    def outcome(self,ctx):
        """One live line on what the new rate does, then anything in the way."""
        s=ctx.scene
        if not self.retiming(s):return
        en=language.current(ctx)=='EN'
        old,new,seconds=timing.preview(s,self.fps)
        fixed=(self.start,self.end)!=workarea.comp(s)
        if not self.keep:
            now=self.end-self.start+1
            text=(f'{old} frames, {seconds:.2f} s → {now/self.fps:.2f} s. Speed changes.' if en
                  else f'{old} 帧，时长 {seconds:.2f} 秒 → {now/self.fps:.2f} 秒，快慢会变')
        elif fixed:
            first,last=self.range(s)
            text=(f'Frames {first} to {last}, as entered. Speed stays the same.' if en
                  else f'范围按你填的 {first} 至 {last} 帧，动画快慢不变')
        else:text=(f'{old} → {new} frames. {seconds:.2f} s stays the same.' if en
                   else f'{old} 帧 → {new} 帧，时长 {seconds:.2f} 秒不变')
        self.layout.label(text=language.native(text),icon='TIME')
        if not self.keep:return
        plan=self.lookup(s)
        def lines(text,icon,alert=False):
            col=self.layout.column(align=True)
            col.alert=alert
            size=46 if en else 26
            for i in range(0,len(text),size):col.label(text=text[i:i+size],icon=icon if not i else 'BLANK1',translate=False)
        if plan.errors:
            for text in plan.errors:lines(language.native(text),'ERROR',True)
            return
        if plan.others:
            names=timing.shorten(plan.others)
            lines('These compositions share the animation and change speed: '+names if en
                  else '这些合成共用同一份动画，快慢会跟着变：'+names,'ERROR',True)
            self.layout.prop(self,'agree',text=language.native('同意一起修改'))
        if plan.notes:
            names='、'.join(plan.notes)
            lines('Not converted: '+', '.join(language.english(n) for n in plan.notes) if en
                  else '不会换算：'+names,'INFO')

    def lookup(self,s):
        plan=PM_Composition.plan
        if not plan or plan.scene!=s:plan=PM_Composition.plan=timing.Plan(s)
        return plan

    def range(self,s):
        """Typed ends win. An end left alone follows the new rate."""
        a,b=workarea.comp(s)
        first,last=timing.Clock(a,self.fps/timing.rate(s)).span(a,b)
        return self.start if self.start!=a else first,self.end if self.end!=b else last

    def retime(self,ctx):
        from . import runner
        s=ctx.scene
        plan=timing.Plan(s)
        if plan.errors:raise ValueError(plan.errors[0])
        if plan.others and not self.agree:
            raise SharedTiming('先勾选「同意一起修改」，或取消勾选「保持动画时长」')
        first,last=self.range(s)
        if last<first:raise ValueError('结束帧不能早于开始帧')
        timing.convert(plan,self.fps,first,last)
        runner.marked.clear()
        runner.tag_selection=None

    def settings(self,s):
        s.render.resolution_x,s.render.resolution_y=self.width,self.height
        if abs(self.fps-s.render.fps/s.render.fps_base)>.0001:
            s.render.fps=round(self.fps)
            s.render.fps_base=s.render.fps/self.fps
        if (self.start,self.end)!=workarea.comp(s):workarea.set_comp(s,self.start,self.end)

    def execute(self,ctx):
        from . import runner
        try:
            if not runner or ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or runner.drag:
                raise ValueError('请停止播放并回到物体模式')
            if self.origin and str(ctx.scene.session_uid)!=self.origin:raise ValueError('当前场景已更改')
            if not ctx.scene.is_editable or ctx.scene.library:raise ValueError('当前场景不可编辑')
            if self.kind not in ('settings','trim','new','pack','insert'):raise ValueError('未知合成操作')
            if self.kind in ('settings','trim','new') and self.end<self.start:
                raise ValueError('结束帧不能早于开始帧')
            if self.kind in ('settings','trim'):
                s=ctx.scene
                if self.kind=='settings':
                    if not self.title.strip():raise ValueError('请填写合成名称')
                    from . import layout_setting
                    if not self.properties.is_property_set('keep'):self.keep=layout_setting(ctx.preferences,'keep_timing')
                    if self.retiming(s) and self.keep:
                        self.retime(ctx)
                        self.fps=timing.rate(s)
                        self.start,self.end=workarea.comp(s)
                    layout_setting(ctx.preferences,'keep_timing',self.keep)
                    if s.name!=self.title:s.name=self.title.strip()
                    self.settings(s)
                else:
                    workarea.set_comp(s,self.start,self.end)
                runner.zoom(s)
                runner.redraw_views()
                return {'FINISHED'}
            if runner.solo or any(space.local_view for _,space in runner.solo_areas()):
                raise ValueError('请先退出独显或局部视图')
            if runner.editor and runner.editor.focus and not runner.editor.apply(runner,ctx):
                raise ValueError('请先修正表达式')
            if self.kind=='insert':
                target=bpy.data.scenes.get(self.title)
                if not target or target==ctx.scene:raise ValueError('无法引用当前场景')
                ob=instance(target,root(ctx.scene) or ctx.scene.collection)
                ctx.view_layer.update()
            else:
                if not self.title.strip():raise ValueError('请填写合成名称')
                objects=None
                if self.kind=='pack':
                    objects={ctx.view_layer.objects.get(n) for n in json.loads(self.layers)}
                    if None in objects:raise ValueError('图层已更改，请重新选择')
                target,ob=create(ctx,self.title.strip(),objects)
            if ob:
                runner.mode=0
                runner.search=''
                runner.only=False
                runner.apply_layer_selection(ctx,[ob.name])
                runner.reveal=True
            else:
                if self.properties.is_property_set('width'):self.settings(target)
                navigate(runner,ctx,target)
            return {'FINISHED'}
        except (ValueError,RuntimeError,TypeError,KeyError) as ex:
            self.report({'WARNING'},language.native(str(ex)))
            if isinstance(ex,SharedTiming) and ctx.area:
                # Keep what was typed and show the question again.
                bpy.ops.pm.composition('INVOKE_DEFAULT',resume=True,**{k:getattr(self,k) for k in
                    ('kind','title','width','height','fps','start','end','keep')})
            return {'CANCELLED'}
        finally:PM_Composition.plan=None


class SharedTiming(ValueError):pass


def blank_menu(menu,ctx):
    for label,cmd in (('合成设置…    Ctrl K','settings'),('新建合成…    Ctrl N','new'),('合成层级    Tab','tree')):
        menu.layout.operator('pm.command',text=label).cmd='comp:'+cmd
    from . import marker_label
    menu.layout.separator()
    menu.layout.operator('pm.command',text=marker_label(ctx.scene)).cmd='marker'


def carry_tags(source,target):
    """A folder that becomes a layer, or the other way round, keeps its markers."""
    for tag in source.pm_tags:
        new=target.pm_tags.add()
        new.name,new.frame,new.color=tag.name,tag.frame,tag.color
    source.pm_tags.clear()


def menu(menu,ctx):
    from . import runner
    s=ctx.scene
    layout=menu.layout
    def item(label,cmd,checked=False):
        layout.operator('pm.command',text=label,icon='CHECKMARK' if checked else 'NONE').cmd='comp:'+cmd
    item('新建合成…    Ctrl N','new')
    item('预合成所选图层…    Ctrl Shift C','pack')
    item('合成设置…    Ctrl K','settings')
    item('合成层级    Tab','tree')
    if s.use_preview_range:item('合成范围裁到工作区…    Ctrl Shift X','trim')
    child=source(s.objects.get(runner.obj))
    if child:item('进入  '+child.name,'open')
    if child:item('解除预合成','unpack')
    parent=previous(runner,s)
    if parent:item('返回  '+parent.name,'back')
    layout.separator()
    layout.label(text='切换场景')
    for scene in bpy.data.scenes:item(scene.name,'switch:'+scene.name,scene==s)
    available=[scene for scene in bpy.data.scenes if scene!=s and root(scene)
               and not contains(root(scene),root(s) or s.collection)]
    if available:
        layout.separator()
        layout.label(text='添加为合成图层')
        for scene in available:item(scene.name,'insert:'+scene.name)


def command(view,ctx,action):
    try:
        if action=='menu':
            view.open_menu(menu,position=(getattr(view,'mouse',(200,0))[0],view.H))
        elif action=='tree':view.open_menu(hierarchy)
        elif action in ('new','pack','settings','trim'):bpy.ops.pm.composition('INVOKE_DEFAULT',kind=action)
        elif action=='recent':navigate(view,ctx,history(view,ctx.scene) or previous(view,ctx.scene),True)
        elif action in ('next','prev'):
            scenes=list(bpy.data.scenes)
            idx=scenes.index(ctx.scene)+(1 if action=='next' else -1)
            navigate(view,ctx,scenes[idx%len(scenes)])
        elif action.startswith('jump:'):navigate(view,ctx,bpy.data.scenes.get(action[5:]),True)
        elif action.startswith('insert:'):bpy.ops.pm.composition('EXEC_DEFAULT',kind='insert',title=action[7:])
        elif action.startswith('switch:'):navigate(view,ctx,bpy.data.scenes.get(action[7:]))
        elif action=='open':navigate(view,ctx,source(ctx.scene.objects.get(view.obj)),True)
        elif action=='unpack':
            from . import workflow
            layer=ctx.scene.objects.get(view.obj)
            if not source(layer):raise ValueError('请选择预合成')
            inside=set(layer.instance_collection.all_objects)
            if any((o in inside)!=(o.parent in inside) for o in bpy.data.objects if o.parent):
                # Copies would lose layers bound across the border: hand back the originals.
                from . import folders
                folders.command(view,ctx,'restore')
                return
            workflow.duplicate(view,ctx,unpack=layer)
        elif action=='back':navigate(view,ctx,previous(view,ctx.scene),True)
    except (ValueError,RuntimeError) as ex:view.report({'WARNING'},str(ex))
