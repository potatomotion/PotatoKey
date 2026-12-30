"""Default layer properties. Reading the panel never creates a material or animation."""
import bpy
from bpy.props import StringProperty,FloatVectorProperty
from . import curves,OPACITY_TYPES,action_slot_shared,language

def fields(o):
    data=o.data
    if o.type=='LIGHT':
        yield '灯光',[('energy','强度' if data.type=='SUN' else '功率','' if data.type=='SUN' else ' W'),('RGB','颜色','')]
    elif o.type=='CAMERA':
        items=[('display_size','显示大小','')]
        if data.type=='ORTHO':items.append(('ortho_scale','正交大小',''))
        else:items.extend([('lens','焦距',' mm'),('sensor_width','传感器宽度',' mm')])
        yield '摄像机',items
    elif o.type in OPACITY_TYPES:
        yield '颜色',[('RGB','基础颜色','')]
        if o.type=='CURVE' and data.bevel_mode=='ROUND':
            enabled=dashed(o)
            items=[(RADIUS if enabled else 'bevel_depth','半径',''),
                   ('bevel_factor_start','起点',''),('bevel_factor_end','终点',''),
                   ('DASH_SWITCH','虚线','')]
            if enabled:
                items.extend([(OFFSET,'偏移',''),(LENGTH,'长度',''),(GAP,'间隔','')])
            yield '路径',items

def tint(o,create=False):
    if o.type=='LIGHT':return o.data,'color'
    mat=o.active_material
    if not mat and create:
        if not o.data.is_editable or o.data.users>1:raise ValueError('请先独立化共享数据')
        mat=bpy.data.materials.new('PM · '+o.name)
        mat.use_nodes=True
        if o.material_slots:o.active_material=mat
        else:o.data.materials.append(mat)
    if not mat:return None,''
    if not mat.node_tree:return mat,'diffuse_color'
    tree=mat.node_tree
    nodes=[n for n in tree.nodes if n.type=='BSDF_PRINCIPLED']
    if len(nodes)!=1 or nodes[0].inputs['Base Color'].is_linked:return None,''
    return tree,nodes[0].inputs['Base Color'].path_from_id('default_value')

def validate(o,owner,path):
    if o.pm_lock or not o.is_editable or not owner.is_editable or owner.library:
        raise ValueError('图层已锁定或不可编辑')
    if owner.users-int(owner.use_fake_user)>1 or (owner!=o.data and not (o.type=="CURVE" and dash_modifier(o) and owner==dash_modifier(o).node_group) and o.active_material and
            (o.active_material.users-int(o.active_material.use_fake_user)>1 or
             (o.data.users>1 and o.material_slots[o.active_material_index].link=='DATA'))):
        raise ValueError('请先独立化共享数据或材质')
    ad=owner.animation_data
    if ad and (ad.nla_tracks or action_slot_shared(owner) or (ad.action and ad.action.library) or
               any(fc.data_path==path for fc in ad.drivers)):
        raise ValueError('该属性由其他动画控制')
    if any(c.data_path==path and (c.lock or c.mute or c.modifiers or c.sampled_points or
           (c.group and (c.group.lock or c.group.mute))) for c in curves(owner)):
        raise ValueError('通道已锁定或不可编辑')

OFFSET='["pm_dash_offset"]'

RADIUS,LENGTH,GAP='Profile','Dash','Gap'
SOCKETS=(RADIUS,LENGTH,GAP)

def dashed(o):
    mod=dash_modifier(o)
    return bool(mod and not o.get('_pm_dash_disabled'))

def socket(tree,attr):
    node=dash_node(tree,attr)
    return node.inputs['Radius'] if attr==RADIUS else node.outputs[0]

def lower_bound(o,attr,start):
    if attr==RADIUS:return .00001
    other=GAP if attr==LENGTH else LENGTH
    remaining=socket(dash_modifier(o).node_group,other).default_value
    span=max((sp.calc_length() for sp in o.data.splines),default=0)
    return min(start,max(.001,span/512-remaining))

def binding(o,attr):
    if attr=='RGB':return tint(o)
    if attr in SOCKETS:
        tree=dash_modifier(o).node_group
        return tree,socket(tree,attr).path_from_id('default_value')
    return o.data,attr

def scalar_value(data,path):
    if path==OFFSET:return data.get('pm_dash_offset',0.)
    return data.path_resolve(path)

def token(o,path):
    return f'!{o.data.session_uid}:{path}'

def scalar(o,key):
    for group,attrs in fields(o):
        for path,label,unit in attrs:
            if path not in ('RGB','DASH_SWITCH') and token(o,path)==key:
                owner,raw=binding(o,path)
                validate(o,owner,raw)
                if any(c.data_path==raw and c.keyframe_points for c in curves(owner)):
                    break
                return path
    raise ValueError('属性已改变，请重新选择')

def set_rgb(o,owner,path,value):
    owner.path_resolve(path,False)[:3]=value[:]
    if o.type!='LIGHT' and owner!=o.active_material:
        o.active_material.diffuse_color[:3]=value[:]

def sync_diffuse(o,owner,path):
    if o.type=='LIGHT' or owner==o.active_material:return
    mat=o.active_material
    active={fc.array_index for fc in curves(owner) if fc.data_path==path and fc.keyframe_points}
    for i in range(3):
        ad=mat.animation_data
        if ad and (ad.nla_tracks or any(fc.data_path=='diffuse_color' and fc.array_index==i for fc in curves(mat))):continue
        old=ad and ad.drivers.find('diffuse_color',index=i)
        if old:
            if i not in active and any(v.name=='pm_rgb' for v in old.driver.variables):
                mat.driver_remove('diffuse_color',i)
            continue
        if i not in active:continue
        driver=mat.driver_add('diffuse_color',i).driver
        driver.type='AVERAGE'
        var=driver.variables.new()
        var.name='pm_rgb'
        var.type='SINGLE_PROP'
        target=var.targets[0]
        target.id_type='MATERIAL'
        target.id=mat
        target.data_path=f'node_tree.{path}[{i}]'

def insert_key(owner,path,index,frame):
    """Key as After Effects does: new keys are linear, existing easing stays as it is."""
    def tracks():return [c for c in curves(owner) if c.data_path==path and (index<0 or c.array_index==index)]
    def at(c):return next((j for j,k in enumerate(c.keyframe_points) if abs(k.co.x-frame)<.0001),None)
    old={c.array_index for c in tracks() if at(c) is not None}
    if not owner.keyframe_insert(path,index=index,frame=frame):return False
    for c in tracks():
        j=at(c)
        if j is None or c.array_index in old:continue
        keys=c.keyframe_points
        # Between two keys Blender keeps the shape of the curve it lands on.
        if j in (0,len(keys)-1) or keys[j-1].interpolation=='LINEAR':
            keys[j].interpolation='LINEAR'
            keys[j].handle_left_type=keys[j].handle_right_type='VECTOR'
            c.update()
    return True

def edit(o,key,frame,value=None):
    if key.startswith('~'):
        from . import effects
        effects.key(o,key[1:],frame)
        return
    if key!='RGB':
        path=scalar(o,key)
        owner,raw=binding(o,path)
        if path==OFFSET and 'pm_dash_offset' not in owner:owner['pm_dash_offset']=0.
        if not insert_key(owner,raw,-1,frame):raise ValueError('插帧失败')
        return
    if o.pm_lock or not o.is_editable:raise ValueError('图层已锁定或不可编辑')
    owner,path=tint(o,True)
    if not owner:raise ValueError('请在材质节点中调整颜色')
    validate(o,owner,path)
    tracks=[c for c in curves(owner) if c.data_path==path and c.array_index<3 and c.keyframe_points]
    if value is not None:
        set_rgb(o,owner,path,value)
        if not tracks:return
    here=[c for c in tracks if any(abs(k.co.x-frame)<.0001 for k in c.keyframe_points)]
    if value is None and here:
        for c in here:owner.keyframe_delete(path,index=c.array_index,frame=frame)
    else:
        for i in range(3):insert_key(owner,path,i,frame)
    sync_diffuse(o,owner,path)

def dash_modifier(o):
    return next((m for m in o.modifiers if m.type=='NODES' and m.node_group and m.node_group.get('_pm_dash_v1')),None)

def dash_node(tree,key):
    found=next((node for node in tree.nodes if node.get('_pm_role')==key),None)
    found=found or tree.nodes.get(key) or next((node for node in tree.nodes if node.label==key),None)
    if not found and key=='Profile':
        found=next((n for n in tree.nodes if n.bl_idname=='GeometryNodeCurvePrimitiveCircle'),None)
    if not found:raise ValueError('虚线节点缺失，请移除后重建')
    return found

def make_dash(o):
    tree=bpy.data.node_groups.new('PM · 虚线','GeometryNodeTree')
    try:
        for direction in ('INPUT','OUTPUT'):
            tree.interface.new_socket(name='Geometry',in_out=direction,socket_type='NodeSocketGeometry')
        def node(kind,x,y):
            n=tree.nodes.new(kind)
            n.location=(x,y)
            return n
        link=tree.links.new
        src=node('NodeGroupInput',-900,0)
        dst=node('NodeGroupOutput',900,0)
        def calc(op,a,b,x,y):
            n=node('ShaderNodeMath',x,y)
            n.operation=op
            link(a,n.inputs[0])
            if isinstance(b,int):n.inputs[1].default_value=b
            else:link(b,n.inputs[1])
            return n.outputs[0]
        dash=node('ShaderNodeValue',-900,-220)
        gap=node('ShaderNodeValue',-900,-360)
        dash.name=dash.label='Dash'
        gap.name=gap.label='Gap'
        period=calc('ADD',dash.outputs[0],gap.outputs[0],-690,-260)
        length=node('GeometryNodeSplineLength',-690,-60).outputs[0]
        count=calc('DIVIDE',length,period,-500,-60)
        count=calc('ADD',calc('CEIL',count,0,-320,-60),1,-280,-60)
        limit=calc('MINIMUM',count,513,-140,-60)
        dup=node('GeometryNodeDuplicateElements',40,180)
        dup.domain='SPLINE'
        def driven(key,path,y):
            val=node('ShaderNodeValue',-1150,y)
            val.label=key
            out=val.outputs[0]
            driver=out.driver_add('default_value').driver
            driver.type='AVERAGE'
            var=driver.variables.new()
            var.type='SINGLE_PROP'
            target=var.targets[0]
            target.id_type='CURVE'
            target.id=o.data
            target.data_path=path
            return out
        cut=node('GeometryNodeTrimCurve',-800,280)
        cut.mode='FACTOR'
        link(src.outputs[0],cut.inputs[0])
        link(driven('Start','bevel_factor_start',300),cut.inputs[2])
        link(driven('End','bevel_factor_end',150),cut.inputs[3])
        link(cut.outputs[0],dup.inputs['Geometry'])
        phase=calc('FLOORED_MODULO',driven('Offset',OFFSET,-500),period,-420,-400)
        link(limit,dup.inputs['Amount'])
        start=calc('MULTIPLY',dup.outputs['Duplicate Index'],period,240,-70)
        start=calc('ADD',calc('SUBTRACT',start,period,300,-330),phase,380,-330)
        end=calc('ADD',start,dash.outputs[0],420,-210)
        # Cull the previous period and trailing partial periods before meshing.
        delete=node('GeometryNodeDeleteGeometry',470,350)
        delete.domain='CURVE'
        link(dup.outputs[0],delete.inputs[0])
        invalid=calc('MAXIMUM',calc('LESS_THAN',end,0,350,-550),
                     calc('GREATER_THAN',start,length,350,-650),480,-550)
        link(invalid,delete.inputs['Selection'])
        trim=node('GeometryNodeTrimCurve',630,180)
        trim.mode='LENGTH'
        link(delete.outputs[0],trim.inputs[0])
        link(start,trim.inputs[4])
        link(end,trim.inputs[5])
        circle=node('GeometryNodeCurvePrimitiveCircle',850,-180)
        circle.name='Profile'
        circle.inputs['Resolution'].default_value=12
        mesh=node('GeometryNodeCurveToMesh',1080,180)
        mesh.inputs['Fill Caps'].default_value=True
        link(trim.outputs[0],mesh.inputs[0])
        link(circle.outputs[0],mesh.inputs[1])
        dst.location.x=1330
        link(mesh.outputs[0],dst.inputs[0])
        tree['_pm_original_depth']=o.data.bevel_depth
        tree['_pm_dash_v1']=True
        tree['_pm_flow']=True
        for n in (circle,dash,gap):n['_pm_role']=n.name
        mod=o.modifiers.new('PM · 虚线','NODES')
        mod.node_group=tree
        return mod
    except Exception:
        bpy.data.node_groups.remove(tree)
        raise

class PM_Dash(bpy.types.Operator):
    bl_idname='pm.dash'
    bl_label='虚线'
    bl_options={'UNDO','INTERNAL'}
    layer:StringProperty()
    radius:bpy.props.FloatProperty(name='描边半径',default=.01,min=.00001,unit='LENGTH',options={'SKIP_SAVE'})
    dash:bpy.props.FloatProperty(name='线段长度',default=.2,min=.001,unit='LENGTH',options={'SKIP_SAVE'})
    gap:bpy.props.FloatProperty(name='间隔',default=.1,min=.001,unit='LENGTH',options={'SKIP_SAVE'})
    remove:bpy.props.BoolProperty(options={'SKIP_SAVE'})
    batch:bpy.props.BoolProperty(options={'SKIP_SAVE'})
    def execute(self,ctx):
        from . import runner
        names=runner.targets(ctx,self.layer,True) if self.batch and runner else [self.layer]
        jobs=[]
        try:
            for name in names:
                ob=ctx.scene.objects.get(name)
                if not ob or ob.type!='CURVE':continue
                if self.batch and dashed(ob)!=self.remove:continue
                check_path(ob,self.remove)
                jobs.append(ob)
            for ob in jobs:
                set_dashed(ob,not self.remove,None if self.batch else (self.radius,self.dash,self.gap))
        except (ValueError,RuntimeError,KeyError,TypeError) as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}
        if runner:runner.redraw_views()
        return {'FINISHED'} if jobs else {'CANCELLED'}

def check_path(o,remove):
    data=o.data
    mod=dash_modifier(o)
    if o.pm_lock or not o.is_editable or not data.is_editable or data.users>1:
        raise ValueError('请先解锁图层或独立化共享数据')
    if any(c.data_path=='bevel_depth' and c.keyframe_points for c in curves(data)) or (
            data.animation_data and (data.animation_data.nla_tracks or any(c.data_path=='bevel_depth' for c in data.animation_data.drivers))):
        raise ValueError('请使用未绑定描边半径动画的路径')
    if mod:
        for key in SOCKETS:socket(mod.node_group,key)
        if any(c.data_path.startswith(mod.path_from_id()) for c in curves(o)):
            raise ValueError('请先处理虚线修改器的动画')
    if not remove and (data.dimensions!='3D' or data.extrude or data.bevel_mode!='ROUND' or any(m!=mod for m in o.modifiers)):
        raise ValueError('虚线需要无其他修改器的三维圆形描边路径')

def set_dashed(o,enabled,values=None):
    data=o.data
    mod=dash_modifier(o)
    if not enabled:
        if not mod:return
        data.bevel_depth=socket(mod.node_group,RADIUS).default_value
        o['_pm_dash_disabled']=True
        mod.show_viewport=mod.show_render=False
    else:
        if not mod:
            longest=max((sp.calc_length() for sp in data.splines),default=0)
            values=values or (data.bevel_depth or .01,max(.2,longest/340),max(.1,longest/680))
            mod=make_dash(o)
        elif not mod.node_group.get('_pm_flow'):
            old=mod.node_group
            values=values or (data.bevel_depth or socket(old,RADIUS).default_value,
                              socket(old,LENGTH).default_value,socket(old,GAP).default_value)
            new=make_dash(o)
            mod.node_group=new.node_group
            o.modifiers.remove(new)
            if not old.users:bpy.data.node_groups.remove(old)
        if 'pm_dash_offset' not in data:data['pm_dash_offset']=0.
        if mod.node_group.users>1:
            mod.node_group=mod.node_group.copy()
            ad=mod.node_group.animation_data
            for fc in ad.drivers if ad else ():
                for var in fc.driver.variables:
                    for target in var.targets:
                        if target.id_type=='CURVE':target.id=data
        tree=mod.node_group
        animated={fc.data_path for fc in curves(tree) if fc.keyframe_points}
        for key,v in zip(SOCKETS,values or (data.bevel_depth,)):
            sock=socket(tree,key)
            if sock.path_from_id('default_value') not in animated:sock.default_value=v
        data.bevel_depth=0
        o['_pm_dash_disabled']=False
        mod.show_viewport=mod.show_render=True
    o.update_tag()

def preview_tint(self,ctx,state):
    from . import runner
    o=state['obj']
    if not state['owner']:
        owner,path=tint(o,True)
        state.update(owner=owner,path=path,temporary=o.active_material)
    set_rgb(o,state['owner'],state['path'],self.color)
    if runner:runner.redraw_views()

class PM_Tint(bpy.types.Operator):
    bl_idname='pm.tint'
    bl_label='颜色'
    bl_options={'UNDO','INTERNAL'}
    layer:StringProperty()
    color:FloatVectorProperty(size=3,subtype='COLOR',min=0,soft_max=1,options={'SKIP_SAVE'})
    def check(self,ctx):
        for state in getattr(self,"states",[]):preview_tint(self,ctx,state)
        return False
    def invoke(self,ctx,event):
        from . import runner
        self.states=[]
        names=runner.targets(ctx,self.layer,True) if runner else []
        for name in dict.fromkeys([self.layer,*names]):
            o=ctx.scene.objects[name]
            if o.type!='LIGHT' and o.type not in OPACITY_TYPES:continue
            owner,path=tint(o)
            try:
                if owner:validate(o,owner,path)
                elif o.active_material:raise ValueError('请在材质节点中调整颜色')
                elif o.pm_lock or not o.is_editable or not o.data.is_editable or o.data.users>1:
                    raise ValueError('请先解锁图层或独立化共享数据')
            except ValueError as exc:
                self.report({'WARNING'},name+' · '+str(exc))
                return {'CANCELLED'}
            original=tuple(owner.path_resolve(path)[:3]) if owner else (.8,)*3
            self.states.append(dict(obj=o,owner=owner,path=path,original=original,
                diffuse=tuple(o.active_material.diffuse_color) if o.active_material else None,
                slots=len(o.material_slots),temporary=None))
        if not self.states:return {'CANCELLED'}
        self.color=self.states[0]['original']
        return ctx.window_manager.invoke_props_dialog(self,width=260,title=language.native('颜色'))
    def cancel(self,ctx):
        for state in getattr(self,'states',[]):self.restore_one(state)
        self.states=[]
    def restore_one(self,state):
        from . import runner
        o=state['obj']
        temp=state['temporary']
        if temp:
            if o.active_material==temp:
                if state['slots']:o.active_material=None
                else:o.data.materials.pop(index=0)
            if not temp.users:bpy.data.materials.remove(temp)
        elif state['owner']:
            state['owner'].path_resolve(state['path'],False)[:3]=state['original']
            if state['diffuse']:o.active_material.diffuse_color=state['diffuse']
        if runner:runner.redraw_views()
    def draw(self,ctx):
        self.layout.template_color_picker(self,'color',value_slider=True)
        for i,label in enumerate('RGB'):
            self.layout.prop(self,'color',index=i,text=label,slider=True)
    def execute(self,ctx):
        from . import runner
        try:
            for state in getattr(self,'states',[dict(obj=ctx.scene.objects[self.layer])]):
                edit(state['obj'],'RGB',ctx.scene.frame_current_final,self.color)
        except (ValueError,RuntimeError,KeyError,TypeError) as e:
            self.cancel(ctx)
            self.report({'WARNING'},str(e))
            return {'CANCELLED'}
        self.states=[]
        if runner:runner.redraw_views()
        return {'FINISHED'}
