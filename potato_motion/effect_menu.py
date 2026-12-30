"""The Effects menu: Blender's own Add Modifier menu with its categories, icons and search.

Every entry goes through PotatoKey, so it reaches all selected layers and unfolds in the timeline."""
import bpy
from . import effects,language,text_ui

# (id, Chinese, English, entries). An entry is the key of an effect or another group.
# The order and the groups are those of Blender 5.3.
TREE=(
    ('text','文字动画','Text Animation',(('text_presets','预设动画','Presets',text_ui.PRESETS),*text_ui.SINGLES)),
    ('edit','编辑','Edit',('DATA_TRANSFER','MESH_CACHE','MESH_SEQUENCE_CACHE','UV_PROJECT','UV_WARP','VERTEX_WEIGHT_EDIT',
        'VERTEX_WEIGHT_MIX','VERTEX_WEIGHT_PROXIMITY','GREASE_PENCIL_TEXTURE','GREASE_PENCIL_TIME',
        'GREASE_PENCIL_VERTEX_WEIGHT_PROXIMITY','GREASE_PENCIL_VERTEX_WEIGHT_ANGLE')),
    ('generate','生成','Generate',('Array','ARRAY','BEVEL','BOOLEAN','BUILD','Curve to Tube','DECIMATE','EDGE_SPLIT','MASK','MIRROR',
        'MESH_TO_VOLUME','MULTIRES','REMESH','Scatter on Surface','SCREW','SKIN','SOLIDIFY','SUBSURF','TRIANGULATE','VOLUME_TO_MESH',
        'WELD','WIREFRAME','GREASE_PENCIL_ARRAY','GREASE_PENCIL_BUILD','GREASE_PENCIL_DASH','GREASE_PENCIL_ENVELOPE',
        'GREASE_PENCIL_LENGTH','LINEART','GREASE_PENCIL_MIRROR','GREASE_PENCIL_MULTIPLY','GREASE_PENCIL_OUTLINE',
        'GREASE_PENCIL_SIMPLIFY','GREASE_PENCIL_SUBDIV')),
    ('deform','形变','Deform',('ARMATURE','CAST','CURVE','DISPLACE','HOOK','LAPLACIANDEFORM','LATTICE','MESH_DEFORM','SHRINKWRAP',
        'SIMPLE_DEFORM','SMOOTH','CORRECTIVE_SMOOTH','LAPLACIANSMOOTH','SURFACE_DEFORM','WARP','WAVE','VOLUME_DISPLACE',
        'GREASE_PENCIL_ARMATURE','GREASE_PENCIL_HOOK','GREASE_PENCIL_LATTICE','GREASE_PENCIL_NOISE','GREASE_PENCIL_OFFSET',
        'GREASE_PENCIL_SHRINKWRAP','GREASE_PENCIL_SMOOTH','GREASE_PENCIL_THICKNESS')),
    ('normals','法向','Normals',('NORMAL_EDIT','WEIGHTED_NORMAL','Smooth by Angle')),
    ('physics','物理','Physics',('CLOTH','COLLISION','DYNAMIC_PAINT','EXPLODE','FLUID','OCEAN','PARTICLE_INSTANCE','PARTICLE_SYSTEM','SOFT_BODY')),
    ('color','颜色','Color',('GREASE_PENCIL_COLOR','GREASE_PENCIL_OPACITY','GREASE_PENCIL_TINT')),
    ('visual','视觉效果','Visual Effects',('FX_BLUR','FX_COLORIZE','FX_FLIP','FX_GLOW','FX_PIXEL','FX_RIM','FX_SHADOW','FX_SWIRL','FX_WAVE')),
    None,
    ('geometry','几何数据','Geometry',(('write','写入','Write',('Capture Rest Geometry',)),'Geometry Input')),
    ('hair','毛发','Hair',(
        ('hair_deform','塑形','Deformation',('Blend Hair Curves','Displace Hair Curves','Frizz Hair Curves','Hair Curves Noise','Roll Hair Curves',
            'Rotate Hair Curves','Shrinkwrap Hair Curves','Smooth Hair Curves','Straighten Hair Curves','Trim Hair Curves')),
        ('hair_generate','生成','Generation',('Duplicate Hair Curves','Generate Hair Curves','Interpolate Hair Curves')),
        ('hair_guides','引导','Guides',('Braid Hair Curves','Clump Hair Curves','Create Guide Index Map','Curl Hair Curves')),
        ('hair_utility','实用工具','Utility',('Attach Hair Curves to Surface','Redistribute Curve Points','Restore Curve Segment Length')),
        ('hair_write','写入','Write',('Set Hair Curve Profile',)))),
    ('instances','实例','Instances',('Instance on Elements','Randomize Transforms')),
    ('simulation','模拟','Simulation',('Cloth Dynamics (Experimental)','Collider','Hair Dynamics')),
    None,
    'NODES',
)
TITLE='添加效果','Add Effect'
OWN='自己的节点组','My Node Groups'
# Blender names the new array Array and the old one Array (Legacy), without an icon.
NAMES={'Array':('阵列','Array'),'ARRAY':('阵列（旧版）','Array (Legacy)')}

def english():return language.current(bpy.context)=='EN'

def names(e):
    """The name in the current language, then the other one."""
    pair=NAMES.get(e.key,(e.zh,e.en))
    return pair[::-1] if english() else pair

def icon(e):return 'NONE' if e.key=='ARRAY' else e.icon

def keys(group):
    for entry in group[3]:
        if isinstance(entry,str):yield entry
        else:yield from keys(entry)

PLACE={key:group[1:3] for group in TREE if isinstance(group,tuple) for key in keys(group)}
def category(e):return (OWN if e.key[0]=='#' else PLACE.get(e.key,TITLE))[english()]


# ---- the menus

def offered(ctx):
    """The effects for the selected layers, by key."""
    from . import console,runner
    if not runner:return {}
    hidden=console.settings(ctx)['hidden']
    return {e.key:e for e in effects.catalogue(targets(runner,ctx)) if e.key not in hidden}

def collecting():
    """Blender's search popup is reading the menus, none of them is on screen."""
    return bool(getattr(bpy.context,'is_menu_search',False))

def item(layout,e):
    first,other=names(e)
    # In Chinese the row in the search also has the English name, so that both can be typed.
    if first!=other and not english() and collecting():first=f'{first}  {other}'
    layout.operator('pm.command',text=first,translate=False,icon=icon(e)).cmd='fxadd:'+e.key

def fill(layout,entries,found):
    for entry in entries:
        if entry is None:layout.separator()
        elif isinstance(entry,str):
            if entry in found:item(layout,found[entry])
        elif any(key in found for key in keys(entry)):
            layout.menu('PM_MT_fx_'+entry[0],text=entry[1+english()],translate=False)

class Group:
    bl_options={'SEARCH_ON_KEY_PRESS'}
    def draw(self,ctx):fill(self.layout,self.group[3],offered(ctx))

class PM_MT_effects(bpy.types.Menu):
    bl_idname='PM_MT_effects'
    bl_label=''
    bl_options={'SEARCH_ON_KEY_PRESS'}
    def draw(self,ctx):
        layout=self.layout
        found=offered(ctx)
        layout.label(text=TITLE[english()],translate=False)
        layout.separator()
        if not collecting():
            layout.operator_context='INVOKE_REGION_WIN'
            layout.operator('wm.search_single_menu',text='Search…' if english() else '搜索…',translate=False,icon='VIEWZOOM').menu_idname=self.bl_idname
            layout.separator()
        fill(layout,TREE,found)
        if any(key[0]=='#' for key in found):layout.menu('PM_MT_fx_own',text=OWN[english()],translate=False)

class PM_MT_fx_own(bpy.types.Menu):
    bl_idname='PM_MT_fx_own'
    bl_label='Node Groups'
    bl_options={'SEARCH_ON_KEY_PRESS'}
    def draw(self,ctx):
        for key,e in offered(ctx).items():
            if key[0]=='#':item(self.layout,e)

def build(groups):
    for group in groups:
        if isinstance(group,tuple):
            name='PM_MT_fx_'+group[0]
            yield type(name,(Group,bpy.types.Menu),{'bl_idname':name,'bl_label':group[2],'group':group})
            yield from build(group[3])

CLASSES=(PM_MT_effects,PM_MT_fx_own,*build(TREE))


# ---- the timeline

def targets(view,ctx):
    """The selected layers that can be edited."""
    from . import console
    rows=view.layers or ([view.obj] if view.obj else [])
    return console.usable(o for n in rows if (o:=ctx.view_layer.objects.get(n)))

def show(view,ctx):
    objects=targets(view,ctx)
    if (view.layers or view.obj) and not objects:
        view.say('图层已锁定')
        return
    if objects and not effects.catalogue(objects):
        view.say('合成、灯光、摄像机和空对象不能加效果')
        return
    view.popup=None
    view.menu_open=True    # Until the timeline gets its next event: a menu keeps them all
    view.set_divider_cursor(False)
    view.area.tag_redraw()
    bpy.ops.wm.call_menu('INVOKE_DEFAULT',name=PM_MT_effects.bl_idname)

def choose(view,ctx,key):
    from . import console
    view.menu_open=False
    e=console.entry(key)
    objects=targets(view,ctx)
    if not e:view.say('节点组已改变，请重新搜索')
    elif not objects:view.say('请先选择图层')
    else:effects.apply(view,ctx,objects,e)

def register():
    for cls in CLASSES:bpy.utils.register_class(cls)

def unregister():
    for cls in reversed(CLASSES):bpy.utils.unregister_class(cls)
