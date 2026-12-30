"""Blender modifiers as layer effects: search, add, edit and key.

Nothing is copied. Every row reads and writes the modifier itself, so the
Properties editor and the timeline always show the same data."""
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
import blf
import bpy
from . import language

CATEGORY='效果'

# id | official Chinese name | other words people search for | pinyin of all of them
TABLE='''DATA_TRANSFER|数据传递||shu-ju-chuan-di
NORMAL_EDIT|法线编辑||fa-xian-bian-ji
WEIGHTED_NORMAL|加权法向||jia-quan-fa-xiang
UV_PROJECT|UV 投射||uv-tou-she
UV_WARP|UV 偏移||uv-pian-yi
VERTEX_WEIGHT_EDIT|顶点权重编辑||ding-dian-quan-zhong-bian-ji
VERTEX_WEIGHT_MIX|顶点权重混合||ding-dian-quan-zhong-hun-he
VERTEX_WEIGHT_PROXIMITY|顶点权重邻近||ding-dian-quan-zhong-lin-jin
MESH_CACHE|网格缓存||wang-ge-huan-cun
MESH_SEQUENCE_CACHE|网格序列缓存||wang-ge-xu-lie-huan-cun
ARRAY|阵列|重复排列 复制|zhen-lie chong-fu-pai-lie fu-zhi
BEVEL|倒角|圆角|dao-jiao yuan-jiao
BOOLEAN|布尔|挖洞 切割|bu-er wa-dong qie-ge
BUILD|建形|生长 出现|jian-xing sheng-zhang chu-xian
DECIMATE|精简|减面|jing-jian jian-mian
EDGE_SPLIT|拆边||chai-bian
MASK|遮罩||zhe-zhao
MIRROR|镜像|对称|jing-xiang dui-chen
REMESH|重构网格|体素|chong-gou-wang-ge ti-su
SCREW|螺旋|旋转成形 车削|luo-xuan xuan-zhuan-cheng-xing che-xiao
SKIN|蒙皮||meng-pi
SOLIDIFY|实体化|厚度 加厚 挤出|shi-ti-hua hou-du jia-hou ji-chu
SUBSURF|表面细分|细分曲面 平滑|biao-mian-xi-fen xi-fen-qu-mian ping-hua
TRIANGULATE|三角化||san-jiao-hua
VOLUME_TO_MESH|体积转为网格||ti-ji-zhuan-wei-wang-ge
WELD|焊接|合并顶点|han-jie he-bing-ding-dian
WIREFRAME|线框||xian-kuang
ARMATURE|骨架|骨骼|gu-jia gu-ge
CAST|铸型|球化 变球|zhu-xing qiu-hua bian-qiu
CURVE|曲线|沿曲线 路径变形|qu-xian yan-qu-xian lu-jing-bian-xing
DISPLACE|置换|噪波 起伏|zhi-huan zao-bo qi-fu
HOOK|钩挂||gou-gua
LAPLACIANDEFORM|拉普拉斯形变||la-pu-la-si-xing-bian
LATTICE|晶格||jing-ge
MESH_DEFORM|网格形变||wang-ge-xing-bian
SHRINKWRAP|缩裹|收缩包裹 吸附 贴合|suo-guo shou-suo-bao-guo xi-fu tie-he
SIMPLE_DEFORM|简易形变|扭曲 弯曲 锥化 拉伸|jian-yi-xing-bian niu-qu wan-qu zhui-hua la-shen
SMOOTH|平滑||ping-hua
CORRECTIVE_SMOOTH|矫正平滑||jiao-zheng-ping-hua
LAPLACIANSMOOTH|拉普拉斯平滑||la-pu-la-si-ping-hua
SURFACE_DEFORM|表面形变||biao-mian-xing-bian
WARP|弯绕||wan-rao
WAVE|波浪|水波|bo-lang shui-bo
OCEAN|洋面|海洋 海面|yang-mian hai-yang hai-mian
PARTICLE_INSTANCE|粒子实例||li-zi-shi-li
MESH_TO_VOLUME|网格转为体积||wang-ge-zhuan-wei-ti-ji
VOLUME_DISPLACE|体积置换||ti-ji-zhi-huan
MULTIRES|多级精度||duo-ji-jing-du
CLOTH|布料||bu-liao
COLLISION|碰撞||peng-zhuang
DYNAMIC_PAINT|动态绘画||dong-tai-hui-hua
EXPLODE|爆破|爆炸|bao-po bao-zha
FLUID|流体||liu-ti
PARTICLE_SYSTEM|粒子系统||li-zi-xi-tong
SOFT_BODY|软体||ruan-ti
NODES|几何节点||ji-he-jie-dian
GREASE_PENCIL_VERTEX_WEIGHT_PROXIMITY|顶点权重邻近||ding-dian-quan-zhong-lin-jin
GREASE_PENCIL_VERTEX_WEIGHT_ANGLE|顶点权重角度||ding-dian-quan-zhong-jiao-du
GREASE_PENCIL_COLOR|色相 / 饱和度|颜色|se-xiang-bao-he-du yan-se
GREASE_PENCIL_TINT|染色||ran-se
GREASE_PENCIL_OPACITY|不透明度||bu-tou-ming-du
GREASE_PENCIL_TIME|时间偏移||shi-jian-pian-yi
GREASE_PENCIL_TEXTURE|纹理映射||wen-li-ying-she
GREASE_PENCIL_ARRAY|阵列|重复排列|zhen-lie chong-fu-pai-lie
GREASE_PENCIL_BUILD|建形|生长 书写|jian-xing sheng-zhang shu-xie
GREASE_PENCIL_LENGTH|长度||chang-du
GREASE_PENCIL_MIRROR|镜像|对称|jing-xiang dui-chen
GREASE_PENCIL_MULTIPLY|多个笔画||duo-ge-bi-hua
GREASE_PENCIL_SIMPLIFY|简化||jian-hua
GREASE_PENCIL_SUBDIV|细分||xi-fen
GREASE_PENCIL_ENVELOPE|封套||feng-tao
GREASE_PENCIL_OUTLINE|轮廓|描边|lun-kuo miao-bian
GREASE_PENCIL_HOOK|钩挂||gou-gua
GREASE_PENCIL_NOISE|噪波|抖动|zao-bo dou-dong
GREASE_PENCIL_OFFSET|偏移||pian-yi
GREASE_PENCIL_SMOOTH|平滑||ping-hua
GREASE_PENCIL_THICKNESS|粗细||cu-xi
GREASE_PENCIL_LATTICE|晶格||jing-ge
GREASE_PENCIL_DASH|点划线|虚线|dian-hua-xian xu-xian
GREASE_PENCIL_ARMATURE|骨架|骨骼|gu-jia gu-ge
GREASE_PENCIL_SHRINKWRAP|缩裹|贴合|suo-guo tie-he
LINEART|线条画||xian-tiao-hua
FX_BLUR|模糊||mo-hu
FX_COLORIZE|上色||shang-se
FX_FLIP|翻转||fan-zhuan
FX_GLOW|辉光|发光|hui-guang fa-guang
FX_PIXEL|像素化|马赛克|xiang-su-hua ma-sai-ke
FX_RIM|边缘光||bian-yuan-guang
FX_SHADOW|阴影|投影|yin-ying tou-ying
FX_SWIRL|漩涡||xuan-wo
FX_WAVE|波浪畸变||bo-lang-ji-bian
Smooth by Angle|按角度平滑||an-jiao-du-ping-hua
Scatter on Surface|在表面上散布|散布|zai-biao-mian-shang-san-bu san-bu
Randomize Transforms|随机变换||sui-ji-bian-huan
Instance on Elements|实例化于元素上||shi-li-hua-yu-yuan-su-shang
Curve to Tube|曲线转为管形|管子|qu-xian-zhuan-wei-guan-xing guan-zi
Array|阵列（节点）|环形阵列|zhen-lie-jie-dian huan-xing-zhen-lie
Geometry Input|几何体输入||ji-he-ti-shu-ru
Capture Rest Geometry|捕捉静置几何体||bu-zhuo-jing-zhi-ji-he-ti
Hair Dynamics|毛发动力学||mao-fa-dong-li-xue
Collider|碰撞体||peng-zhuang-ti
Cloth Dynamics (Experimental)|布料动力学（实验性）||bu-liao-dong-li-xue
Blend Hair Curves|混合毛发曲线||hun-he-mao-fa-qu-xian
Displace Hair Curves|置换毛发曲线||zhi-huan-mao-fa-qu-xian
Frizz Hair Curves|弯曲毛发曲线||wan-qu-mao-fa-qu-xian
Hair Curves Noise|毛发曲线噪波||mao-fa-qu-xian-zao-bo
Roll Hair Curves|卷曲毛发曲线||juan-qu-mao-fa-qu-xian
Rotate Hair Curves|旋转毛发曲线||xuan-zhuan-mao-fa-qu-xian
Shrinkwrap Hair Curves|缩裹毛发曲线||suo-guo-mao-fa-qu-xian
Smooth Hair Curves|平滑毛发曲线||ping-hua-mao-fa-qu-xian
Straighten Hair Curves|拉直毛发曲线||la-zhi-mao-fa-qu-xian
Trim Hair Curves|修剪毛发曲线||xiu-jian-mao-fa-qu-xian
Duplicate Hair Curves|复制毛发曲线||fu-zhi-mao-fa-qu-xian
Generate Hair Curves|生成毛发曲线||sheng-cheng-mao-fa-qu-xian
Interpolate Hair Curves|插值毛发曲线||cha-zhi-mao-fa-qu-xian
Braid Hair Curves|编织毛发曲线|辫子|bian-zhi-mao-fa-qu-xian bian-zi
Clump Hair Curves|束发曲线||shu-fa-qu-xian
Create Guide Index Map|创建引导编号映射||chuang-jian-yin-dao-bian-hao-ying-she
Curl Hair Curves|卷发曲线||juan-fa-qu-xian
Attach Hair Curves to Surface|毛发曲线附着到表面||mao-fa-qu-xian-fu-zhuo-dao-biao-mian
Redistribute Curve Points|重新分布曲线点||chong-xin-fen-bu-qu-xian-dian
Restore Curve Segment Length|恢复曲线段长度||hui-fu-qu-xian-duan-chang-du
Set Hair Curve Profile|设置毛发曲线轮廓||she-zhi-mao-fa-qu-xian-lun-kuo'''

CURVEY=set('ARRAY BEVEL BUILD DECIMATE EDGE_SPLIT MIRROR REMESH SCREW SOLIDIFY SUBSURF TRIANGULATE WELD ARMATURE '
           'CAST CURVE HOOK LATTICE MESH_DEFORM SHRINKWRAP SIMPLE_DEFORM SMOOTH WARP WAVE MESH_CACHE MESH_SEQUENCE_CACHE SOFT_BODY'.split())
CAGE=set('ARMATURE CAST CURVE HOOK LATTICE MESH_DEFORM SHRINKWRAP SIMPLE_DEFORM WARP WAVE MESH_CACHE SOFT_BODY'.split())
VOLUME={'MESH_TO_VOLUME','VOLUME_DISPLACE'}
NODES={'MESH','CURVE','FONT','CURVES','VOLUME'}
SOURCE='_pm_effect_asset'
# The node effects that Blender's own menu shows with an icon.
ICONS={'Array':'MOD_ARRAY','Curve to Tube':'MOD_CURVE_TO_TUBE','Scatter on Surface':'MOD_SCATTER_ON_SURFACE'}

# The settings worth seeing first. Everything else waits behind "more".
FIRST={k:v.split() for k,v in {
    'ARRAY':'fit_type count fit_length curve use_relative_offset relative_offset_displace use_constant_offset constant_offset_displace use_object_offset offset_object',
    'BEVEL':'width width_pct segments profile offset_type limit_method angle_limit affect',
    'BOOLEAN':'operation operand_type object collection solver',
    'BUILD':'frame_start frame_duration use_reverse use_random_order seed',
    'DECIMATE':'decimate_type ratio iterations angle_limit',
    'MIRROR':'use_axis mirror_object use_clip use_mirror_merge merge_threshold use_bisect_axis',
    'REMESH':'mode voxel_size adaptivity octree_depth scale sharpness use_smooth_shade',
    'SCREW':'angle screw_offset iterations axis steps render_steps object',
    'SOLIDIFY':'thickness offset use_even_offset use_rim solidify_mode',
    'SUBSURF':'subdivision_type levels render_levels',
    'WIREFRAME':'thickness offset use_replace use_even_offset use_boundary',
    'CAST':'cast_type factor radius size use_x use_y use_z object',
    'CURVE':'object deform_axis',
    'DISPLACE':'strength mid_level direction texture texture_coords',
    'LATTICE':'object strength',
    'SHRINKWRAP':'target wrap_method wrap_mode offset',
    'SIMPLE_DEFORM':'deform_method angle factor deform_axis limits origin',
    'SMOOTH':'factor iterations use_x use_y use_z',
    'WARP':'object_from object_to strength falloff_type falloff_radius',
    'WAVE':'height width narrowness speed time_offset use_x use_y use_cyclic use_normal',
    'OCEAN':'time geometry_mode size spatial_size viewport_resolution resolution wave_scale choppiness wind_velocity random_seed',
    'WELD':'mode merge_threshold',
    'MASK':'mode vertex_group armature threshold',
    'SKIN':'branch_smoothing use_smooth_shade',
    'VOLUME_TO_MESH':'object threshold adaptivity resolution_mode voxel_size voxel_amount',
}.items()}

def when(attr,*values):return lambda m:getattr(m,attr) in values
# Settings Blender itself hides or ignores in the current mode.
SHOWN={
    ('ARRAY','count'):when('fit_type','FIXED_COUNT'),('ARRAY','fit_length'):when('fit_type','FIT_LENGTH'),
    ('ARRAY','curve'):when('fit_type','FIT_CURVE'),
    ('ARRAY','relative_offset_displace'):when('use_relative_offset',True),
    ('ARRAY','constant_offset_displace'):when('use_constant_offset',True),
    ('ARRAY','offset_object'):when('use_object_offset',True),
    ('ARRAY','merge_threshold'):when('use_merge_vertices',True),
    ('BEVEL','width_pct'):when('offset_type','PERCENT'),
    ('BEVEL','width'):lambda m:m.offset_type!='PERCENT',
    ('BEVEL','angle_limit'):when('limit_method','ANGLE'),
    ('BOOLEAN','object'):when('operand_type','OBJECT'),('BOOLEAN','collection'):when('operand_type','COLLECTION'),
    ('BUILD','seed'):when('use_random_order',True),
    ('DECIMATE','ratio'):when('decimate_type','COLLAPSE'),('DECIMATE','iterations'):when('decimate_type','UNSUBDIV'),
    ('DECIMATE','angle_limit'):when('decimate_type','DISSOLVE'),
    ('MIRROR','merge_threshold'):when('use_mirror_merge',True),
    ('REMESH','voxel_size'):when('mode','VOXEL'),('REMESH','adaptivity'):when('mode','VOXEL'),
    ('REMESH','octree_depth'):lambda m:m.mode!='VOXEL',('REMESH','scale'):lambda m:m.mode!='VOXEL',
    ('REMESH','sharpness'):when('mode','SHARP'),
    ('SIMPLE_DEFORM','angle'):when('deform_method','TWIST','BEND'),
    ('SIMPLE_DEFORM','factor'):when('deform_method','TAPER','STRETCH'),
    ('WARP','falloff_radius'):lambda m:m.falloff_type!='NONE',
    ('VOLUME_TO_MESH','voxel_size'):when('resolution_mode','VOXEL_SIZE'),
    ('VOLUME_TO_MESH','voxel_amount'):when('resolution_mode','VOXEL_AMOUNT'),
}
SKIP={'is_bound','debug_options','open_adaptive_subdivision_panel','open_advanced_panel','filepath','frame_end',
      'spray_layer_name','foam_layer_name','node_group','node_warnings','bakes','panels','properties','bake_directory',
      'bake_target','show_group_selector','show_manage_panel'}
ASKS={'MESH':{('BOOLEAN','object'),('SHRINKWRAP','target'),('SHRINKWRAP','auxiliary_target'),('SURFACE_DEFORM','target'),
              ('MESH_DEFORM','object'),('ARRAY','start_cap'),('ARRAY','end_cap'),('DATA_TRANSFER','object'),('MESH_TO_VOLUME','object')},
      'CURVE':{('CURVE','object'),('ARRAY','curve')},'LATTICE':{('LATTICE','object'),('GREASE_PENCIL_LATTICE','object')},
      'ARMATURE':{('ARMATURE','object'),('MASK','armature'),('GREASE_PENCIL_ARMATURE','object')}}
IDS={'Object':'objects','Collection':'collections','Material':'materials','Texture':'textures','Image':'images'}


# Blender's own dictionary, whatever language its interface is in.
@lru_cache(maxsize=1)
def dictionary():
    import gettext
    try:
        with open(Path(bpy.utils.system_resource('DATAFILES',path='locale'))/'zh_HANS'/'LC_MESSAGES'/'blender.mo','rb') as f:
            return gettext.GNUTranslations(f)
    except (OSError,ValueError,TypeError):return None

@lru_cache(maxsize=4096)
def chinese(text,context=''):
    if not text:return text
    words=dictionary()
    if not words:return text
    for ctx in (context,'','Operator','ID'):
        if ctx=='*':continue
        key=ctx+'\x04'+text if ctx else text
        found=words.gettext(key)
        if found!=key:return found
    return text

def say(text,context=''):
    return text if language.current(bpy.context)=='EN' else chinese(text,context)


@lru_cache(maxsize=1)
def table():
    names={e.identifier:e for cls in (bpy.types.Modifier,bpy.types.ShaderFx) for e in cls.bl_rna.properties['type'].enum_items_static}
    result=[]
    for row in TABLE.splitlines():
        key,zh,also,pinyin=row.split('|')
        node=key!=key.upper()
        if not node and key not in names:continue
        en=key if node else names[key].name
        if key=='Array':en='Array (Nodes)'
        result.append(SimpleNamespace(key=key,zh=zh,en=en,also=also.split(),pinyin=[p.split('-') for p in pinyin.split()],node=node,
                                      icon=ICONS.get(key,'NONE') if node else names[key].icon))
    from . import text_ui
    return result+list(text_ui.entries())

def fits(entry,ob):
    kind=ob.type
    if entry.key.startswith('TEXT_'):return kind=='FONT'
    if entry.node:return kind in NODES-{'VOLUME'}
    if entry.key=='NODES':return kind in NODES or kind in ('POINTCLOUD','GREASEPENCIL')
    if entry.key.startswith(('GREASE_PENCIL_','FX_')) or entry.key=='LINEART':return kind=='GREASEPENCIL'
    if entry.key in VOLUME:return kind=='VOLUME'
    if kind=='MESH':return True
    if kind in ('CURVE','FONT'):return entry.key in CURVEY
    if kind=='SURFACE':return entry.key in CURVEY and entry.key!='MESH_SEQUENCE_CACHE'
    return kind=='LATTICE' and entry.key in CAGE

def own_groups():
    # Node groups made in this file, when marked for use as a modifier.
    for tree in bpy.data.node_groups:
        if tree.bl_idname=='GeometryNodeTree' and tree.is_modifier and not tree.get(SOURCE) and not any(k.startswith('_pm') for k in tree.keys()):
            yield SimpleNamespace(key='#'+tree.name,zh=tree.name,en=tree.name,also=[],pinyin=[],node=True,icon='NONE')

def catalogue(objects):
    """Effects for any of these layers, or all of them when there are none."""
    if not objects:return [*table(),*own_groups()]
    kinds={o.type:o for o in objects}.values()
    return [e for e in (*table(),*own_groups()) if any(fits(e,o) for o in kinds)]

def score(entry,text):
    """Lower is closer. None does not match."""
    if not text:return 0
    best=None
    def offer(v):
        nonlocal best
        if best is None or v<best:best=v
    en=entry.en.casefold()
    flat=re.sub(r'[^0-9a-z\u3400-\u9fff]','',en)
    words=re.findall(r'[0-9a-z]+',en)
    zh=entry.zh.casefold().replace(' ','')
    for j,name in enumerate((zh,*entry.also)):
        at=name.find(text)
        if at>=0:offer((0 if name==text else 1 if at==0 else 3)+(4 if j else 0))
    if flat==text:offer(0)
    elif flat.startswith(text):offer(1)
    elif any(w.startswith(text) for w in words):offer(2)
    elif text in flat:offer(5)
    for j,parts in enumerate(entry.pinyin):
        extra=4 if j else 0
        full=''.join(parts)
        if full==text:offer(extra)
        elif full.startswith(text):offer(1+extra)
        elif any(''.join(parts[k:]).startswith(text) for k in range(1,len(parts))):offer(3+extra)
        initials=''.join(p[0] for p in parts)
        if len(text)>1:
            if initials==text:offer(1+extra)
            elif initials.startswith(text):offer(2+extra)
            elif text in initials:offer(4+extra)
    if best is None and len(text)>2:
        pos=0
        for ch in flat:
            if ch==text[pos]:
                pos+=1
                if pos==len(text):
                    offer(12)
                    break
    return best

def search(objects,text,recent=()):
    text=re.sub(r'[\s/（）()_-]+','',text.casefold())
    order={k:i for i,k in enumerate(recent)}
    rows=[]
    for i,entry in enumerate(catalogue(objects)):
        value=score(entry,text)
        if value is not None:rows.append((value,order.get(entry.key,99),i,entry))
    return [r[-1] for r in sorted(rows,key=lambda r:r[:3])]


def writable(ob):
    if ob.pm_lock:raise ValueError('图层已锁定')
    if ob.library or not ob.is_editable or ob.override_library:raise ValueError('链接图层不可编辑')

def asset(name):
    tree=next((t for t in bpy.data.node_groups if t.get(SOURCE)==name and not t.library),None)
    if tree:return tree
    root=Path(bpy.utils.system_resource('DATAFILES',path='assets'))/'nodes'
    before={t.session_uid for t in bpy.data.node_groups}
    for file in ('geometry_nodes_essentials','geometry_nodes_dynamics_assets','procedural_hair_node_assets'):
        path=root/(file+'.blend')
        if not path.is_file():continue
        with bpy.data.libraries.load(str(path),link=False,assets_only=True) as (src,dst):
            if name in src.node_groups:dst.node_groups=[name]
        if dst.node_groups:break
    else:raise ValueError('这个 Blender 版本里没有此效果')
    tree=dst.node_groups[0]
    # The groups inside it come along. They are not groups the user made.
    for t in bpy.data.node_groups:
        if t.session_uid not in before and not t.library:
            t.asset_clear()
            t[SOURCE]=t.name
    tree[SOURCE]=name
    return tree

def blank(name):
    """A group that passes the geometry through, like the New button of the node editor makes."""
    tree=bpy.data.node_groups.new(name,'GeometryNodeTree')
    tree.is_modifier=True
    for way in ('INPUT','OUTPUT'):tree.interface.new_socket('Geometry',in_out=way,socket_type='NodeSocketGeometry')
    a,b=tree.nodes.new('NodeGroupInput'),tree.nodes.new('NodeGroupOutput')
    a.location.x,b.location.x=-200,200
    tree.links.new(a.outputs[0],b.inputs[0])
    return tree

def add(ob,entry):
    writable(ob)
    # Name new data the way Blender does for the current interface language.
    title=bpy.app.translations.pgettext_data(entry.en if entry.key!='Array' else 'Array')
    if entry.key.startswith('FX_'):return ob.shader_effects.new(title,entry.key)
    if not entry.node:
        made=ob.modifiers.new(title,entry.key)
        if made and entry.key=='NODES':made.node_group=blank(title)
    else:
        tree=bpy.data.node_groups.get(entry.key[1:]) if entry.key.startswith('#') else asset(entry.key)
        if not tree:raise ValueError('节点组已改变，请重新搜索')
        made=ob.modifiers.new(title,'NODES')
        if made:made.node_group=tree
    if not made:raise ValueError('这个图层不能使用此效果')
    return made


# ---- effects already on a layer

def hidden(ob,mod):
    from . import matte,defaults,text_anim
    if mod.type=='BOOLEAN' and matte.modifier(ob)==mod or text_anim.is_ours(mod):return True
    return mod.type=='NODES' and (not mod.node_group or defaults.dash_modifier(ob)==mod)

def listing(ob):
    try:mods=[m for m in ob.modifiers if not hidden(ob,m)]
    except AttributeError:mods=[]
    return mods+list(getattr(ob,'shader_effects',()))

def base_path(mod):
    kind='shader_effects' if isinstance(mod,bpy.types.ShaderFx) else 'modifiers'
    return f'{kind}["{bpy.utils.escape_identifier(mod.name)}"]'

def split_path(path):
    """('modifiers["Bevel"]', 'width')"""
    found=re.match(r'((?:modifiers|shader_effects)\["(?:[^"\\]|\\.)*"\])(?:\.(.*))?$',path)
    return (found[1],found[2] or '') if found else ('','')

def owns(path):
    return path.startswith(('modifiers["','shader_effects["'))

def title(mod):
    if mod.type=='NODES' and mod.node_group:
        name=mod.node_group.get(SOURCE)
        entry=next((e for e in table() if e.key==name),None)
        if not entry:return mod.node_group.name
    else:entry=next((e for e in table() if e.key==mod.type),None)
    if not entry:
        return say(mod.bl_rna.properties['type'].enum_items[mod.type].name)
    return entry.en if language.current(bpy.context)=='EN' else entry.zh

@lru_cache(maxsize=256)
def specs(cls):
    """Editable settings of one modifier class, in display order."""
    base={p.identifier for p in (bpy.types.ShaderFx if issubclass(cls,bpy.types.ShaderFx) else bpy.types.Modifier).bl_rna.properties}
    out=[]
    for p in cls.bl_rna.properties:
        if p.identifier in base or p.identifier in SKIP or p.is_readonly or p.is_hidden:continue
        kind=kind_of(p)
        if kind:out.append((p.identifier,kind))
    return out

def kind_of(p):
    size=getattr(p,'array_length',0)
    if p.type in ('INT','FLOAT'):
        if p.type=='FLOAT' and size in (3,4) and p.subtype in ('COLOR','COLOR_GAMMA'):return 'color'
        return 'number' if size<=4 else ''
    if p.type=='BOOLEAN':return 'bool' if size<=4 else ''
    if p.type=='ENUM':return '' if p.is_enum_flag else 'enum'
    if p.type=='POINTER':return 'data' if p.fixed_type.identifier in IDS else ''
    if p.type=='STRING':
        name=p.identifier
        return 'group' if 'vertex_group' in name or name in ('vertex_weight',) else 'uv' if name=='uv_layer' else ''
    return ''

def setting(mod,holder,attr,path,kind,label,first=True):
    p=holder.bl_rna.properties[attr]
    size=getattr(p,'array_length',0)
    unit='°' if p.subtype in ('ANGLE','EULER') else '%' if p.subtype=='PERCENTAGE' else ''
    letters='RGBA' if kind=='color' else 'XYZW'
    return SimpleNamespace(mod=mod,holder=holder,attr=attr,path=path,kind=kind,label=label,prop=p,size=size,
                           unit=unit,letters=letters,first=first)

def settings(mod):
    from . import text_anim
    base=base_path(mod)
    if mod.type=='NODES' and not isinstance(mod,bpy.types.ShaderFx):
        tree=mod.node_group
        holders=getattr(getattr(mod,'properties',None),'inputs',None)
        if not tree or holders is None:return []
        out=[]
        for item in tree.interface.items_tree:
            if item.item_type!='SOCKET' or item.in_out!='INPUT' or getattr(item,'hide_in_modifier',False):continue
            holder=getattr(holders,item.identifier,None)
            if holder is None or 'value' not in holder.bl_rna.properties:continue
            kind=kind_of(holder.bl_rna.properties['value'])
            if not kind:continue
            name=say(item.name) if tree.get(SOURCE) else item.name
            if text_anim.SPEC in tree and language.current(bpy.context)=='EN':name=item.description or name
            row=setting(mod,holder,'value',f'{base}.properties.inputs.{item.identifier}.value',kind,name)
            if item.socket_type=='NodeSocketRotation' or getattr(item,'subtype','')=='ANGLE':row.unit='°'
            row.item=item
            if text_anim.SPEC in tree and kind=='number':row.step=text_anim.pace(mod,item,row.unit)
            out.append(row)
        return out
    known=specs(type(mod))
    kinds=dict(known)
    first=FIRST.get(mod.type)
    order=[n for n in first if n in kinds] if first else [n for n,_ in known]
    order+=[n for n,_ in known if n not in order]
    out=[]
    for attr in order:
        test=SHOWN.get((mod.type,attr))
        p=mod.bl_rna.properties[attr]
        row=setting(mod,mod,attr,f'{base}.{attr}',kinds[attr],say(p.name,p.translation_context),not first or attr in first)
        row.idle=bool(test and not test(mod))
        out.append(row)
    return out

def locate(ob,path):
    """The live setting behind a data path."""
    base,_=split_path(path)
    if not base:raise ValueError('属性已改变，请重新选择')
    try:mod=ob.path_resolve(base)
    except ValueError:raise ValueError('效果已改变，请重新选择') from None
    row=next((r for r in settings(mod) if r.path==path),None)
    if not row:raise ValueError('属性已改变，请重新选择')
    return row

def tracks(ob,path):
    from . import curves
    return [c for c in curves(ob) if c.data_path==path and c.keyframe_points]

def read(row,axis=0):
    raw=getattr(row.holder,row.attr)
    return raw[axis] if row.size else raw

def write(row,axis,value):
    if row.prop.type in ('INT','FLOAT'):
        value=min(row.prop.hard_max,max(row.prop.hard_min,value))
        if row.prop.type=='INT':value=round(value)
    if row.size:getattr(row.holder,row.attr)[axis]=value
    else:setattr(row.holder,row.attr,value)

def multiplier(ob,path):
    try:return 180/math.pi if locate(ob,path.lstrip('~')).unit=='°' else 1
    except (ValueError,AttributeError):return 1

def unit(ob,path):
    try:return locate(ob,path.lstrip('~')).unit
    except (ValueError,AttributeError):return ''

def pace(row,value):
    p=row.prop
    if getattr(row,'step',None):return row.step
    if p.type=='INT':return .1
    if row.unit=='%':return .5
    if row.unit=='°':return math.radians(.5)
    if p.subtype=='FACTOR' or p.soft_max-p.soft_min<=1:return .005
    return max(.001,abs(value)*.005)

def show(row,axis=0):
    from . import path_number
    value=read(row,axis)
    if row.prop.type=='INT':return str(value)
    if row.unit=='°':return path_number(round(math.degrees(value),3))+'°'
    return path_number(value)+row.unit

def describe(ob,path,axis):
    """Label and effect name of an animated channel."""
    from . import text_anim
    row=locate(ob,path)
    return row.label+(' '+row.letters[axis] if row.size else ''),text_anim.home(row.mod,row.item.identifier) if text_anim.is_ours(row.mod) else row.mod.name


def key(ob,path,frame):
    from . import defaults,guard
    writable(ob)
    guard(ob)
    row=locate(ob,path)
    if not row.prop.is_animatable:raise ValueError('这个参数不能打关键帧')
    if not defaults.insert_key(ob,path,-1,frame):raise ValueError('插帧失败')

def twins(view,ctx,ob,path):
    """The same setting on every selected layer that carries the same effect."""
    from . import text_anim
    base,_=split_path(path)
    mine=ob.path_resolve(base)
    kind=mine.type
    # The inputs of two texts share their numbers, not always their meaning.
    place=text_anim.place(mine,path) if text_anim.is_ours(mine) else None
    for name in dict.fromkeys([ob.name,*view.targets(ctx,ob.name,True)]):
        other=ctx.scene.objects[name]
        try:
            twin=other.path_resolve(base)
            if twin.type==kind and (place is None or text_anim.is_ours(twin) and text_anim.place(twin,path)==place):
                locate(other,path)
                yield other
        except ValueError:continue

def assign(view,ctx,name,path,axis,value):
    from . import defaults,guard
    ob=ctx.scene.objects[name]
    writable(ob)
    frame=ctx.scene.frame_current_final
    for other in list(twins(view,ctx,ob,path)):
        row=locate(other,path)
        keyed=tracks(other,path)
        if keyed:guard(other)
        try:write(row,axis,value)
        except TypeError:
            if other==ob:raise ValueError('这个选项不能用在这里') from None
            continue
        if keyed and not defaults.insert_key(other,path,axis if row.size else -1,frame):raise ValueError('插帧失败')
    finish(view,ctx,'修改效果')

def finish(view,ctx,label):
    view.sync_handle()
    bpy.ops.ed.undo_push(message='PotatoKey · '+language.native(label))


class Slot:
    """One unkeyed number while it is dragged or typed."""
    def __init__(self,ob,path,axis):
        writable(ob)
        self.row=locate(ob,path)
        if self.row.kind not in ('number','color'):raise ValueError('仅支持数值属性')
        self.ob,self.axis=ob,axis
        self.start=float(read(self.row,axis))
        self.minimum,self.maximum=self.row.prop.hard_min,self.row.prop.hard_max
        self.step=pace(self.row,self.start)
    def apply(self,value):
        write(self.row,self.axis,value)
        return read(self.row,self.axis)!=self.start


# ---- rows

def folded(view,ob,mod,count):
    return not view.fx_open.get((ob.name,base_path(mod)),count==1)

def rows(view,ob,channels):
    """Layer rows of every effect. Animated numbers use the ordinary channel rows."""
    mods=listing(ob)
    by={}
    for ci,fc in enumerate(channels):
        if owns(fc.data_path):by.setdefault(fc.data_path,[]).append((ci,fc))
    for mod in mods:
        base=base_path(mod)
        closed=folded(view,ob,mod,len(mods))
        yield ob,-12,(base,mod,not closed)
        if closed:continue
        everything=(ob.name,base) in view.fx_more
        extra=False
        for row in settings(mod):
            match=by.get(row.path,[])
            row.matches=match
            if getattr(row,'idle',False) and not match:continue
            if not row.first and not match:
                extra=True
                if not everything:continue
            if match and row.kind in ('number','color'):
                if row.kind=='color':yield ob,-13,row
                for ci,fc in match:
                    view.fx_tokens.add((ob.name,fc.data_path,fc.array_index))
                    yield ob,ci,(None,fc)
            else:yield ob,-13,row
        if extra:yield ob,-14,(base,everything)

def state(ob):
    """What the rows show, to notice edits made anywhere else."""
    out=[]
    for mod in listing(ob):
        out.append((mod.name,mod.show_viewport,mod.show_render))
        for row in settings(mod):
            raw=getattr(row.holder,row.attr)
            out.append(tuple(raw) if row.size else raw.name if isinstance(raw,bpy.types.ID) else raw)
    return tuple(out)

def whole_state(ob):
    from . import text_ui
    return state(ob)+(text_ui.state(ob) if text_ui.shown(ob) else ())

@bpy.app.handlers.persistent
def watch(scene,graph):
    from . import runner
    if not runner or not runner.fx_seen or runner.drag:return
    try:
        for name,old in runner.fx_seen.items():
            ob=scene.objects.get(name)
            if ob and whole_state(ob)!=old:
                runner.reg.tag_redraw()
                return
    except (ReferenceError,ValueError,AttributeError,KeyError):runner.reg.tag_redraw()


def draw_header(view,ui,ob,c,ry,y):
    base,mod,opened=c
    cols=ui.cols
    left=cols.delta_heading
    cy=y+13
    ui.box(left-22,ry,ui.L-left+22,ui.rh-1,'row')
    ui.box(left-22,ry,ui.L-left+22,1/ui.unit,'well')
    ui.tree(ob.name,ry)
    ui.arrow(left-12,opened)
    on=mod.show_viewport
    x=ui.L-17
    name=title(mod)
    ink='layer_text' if on else 'muted'
    ui.txt(left,y+8,name,ink,13,x-left-14,literal=True)
    if mod.name not in (name,mod.type) and mod.name!=getattr(bpy.types.Modifier.bl_rna.properties['type'].enum_items.get(mod.type),'name',''):
        blf.size(ui.font,round(11*ui.unit))
        at=max(cols.start+2,left+blf.dimensions(ui.font,name)[0]/ui.unit+12)
        if x-at>34:ui.txt(at,y+8,mod.name,'muted',12,x-at-12,literal=True)
    ui.hit(left-22,ry,ui.L-left+22,ui.rh,'fx_open',ob.name,base)
    checkbox(ui,x,cy,on)
    ui.hit(x-11,ry,24,ui.rh,'fx_toggle',ob.name,base)

def checkbox(ui,x,cy,on):
    ui.stamp(x,cy,13,13,2.5,'number_ink' if on else 'well',1,'number_ink' if on else 'muted')
    if on:ui.line([(x-4,cy),(x-1,cy-3),(x+4,cy+3)],'ruler',1.8)

def caption(row):
    raw=getattr(row.holder,row.attr)
    if getattr(row,'options',None):return language.native(raw),bool(raw)
    if row.kind=='enum':
        item=next((e for e in row.prop.enum_items if e.identifier==raw),None)
        return (say(item.name,row.prop.translation_context) if item else str(raw)),bool(item)
    if row.kind=='data':return (raw.name,True) if raw else (language.native('未选择'),False)
    return (raw,True) if raw else (language.native('未选择'),False)

def draw_row(view,ui,ob,row,ry,y):
    """Returns the animated channels whose keys belong on the timeline row."""
    cols=ui.cols
    cy=y+13
    start=min(cols.label-13,max(24,cols.start-78))
    ui.txt(start,y+8,row.label,ui.DIM,13,cols.start-start-4,literal=True)
    ui.hit(start-3,ry,cols.start-start+3,ui.rh,'fx_label',ob.name,row.path)
    match=row.matches
    here=any(abs(k.co.x-ui.frame)<.0001 for _,fc in match for k in fc.keyframe_points)
    if row.prop.is_animatable:
        ui.stopwatch(start-13,cy,here)
        item=('channel_key',ob.name,match[0][1].data_path,match[0][1].array_index) if match and row.kind!='color' else ('default_key',ob.name,'~'+row.path)
        ui.hit(start-23,ry,20,ui.rh,*item)
        cx=cols.keys+1.5*cols.spacing
        if here:ui.timeline_key(cx,cy,'timeline_selected')
        else:ui.line([(cx-4.7,cy),(cx,cy+4.7),(cx+4.7,cy),(cx,cy-4.7),(cx-4.7,cy)],ui.DIM,1.3)
        ui.hit(cx-cols.spacing/2,ry,cols.spacing,ui.rh,*item)
    if row.kind=='number':
        n=row.size or 1
        cell=cols.available/n if row.size else min(110,cols.available)
        for i in range(n):
            x=cols.start+cell*i
            token=('channel_value',ob.name,'~'+row.path,i)
            if view.number_edit and view.number_edit.token==token:
                ui.number_edit(view.number_edit,x,y,cell)
            else:
                if ui.action==token:ui.stamp(x+cell/2,cy,cell-2,17,3,'focus',1.,'guide')
                elif ui.hot==token:ui.stamp(x+cell/2,cy,cell-2,17,3,'hover',.85,'muted')
                ui.txt(x+3,y+8,show(row,i),ui.FG if ui.hot==token else 'number_ink',13,cell-5,literal=True)
            ui.hit(x,ry,cell-1,ui.rh,*token)
    elif row.kind=='bool':
        for i in range(row.size or 1):
            x=cols.start+9+i*34
            if x+12>cols.keys:break
            checkbox(ui,x,cy,bool(read(row,i)))
            if row.size:ui.txt(x+10,y+8,row.letters[i],'muted',12,12,literal=True)
            ui.hit(x-9,ry,33 if row.size else 26,ui.rh,'fx_bool',ob.name,row.path,i)
    elif row.kind=='color':
        color=[min(1,max(0,v)) for v in getattr(row.holder,row.attr)[:3]]
        if row.prop.subtype=='COLOR':color=[v**(1/2.2) for v in color]
        w=min(42,cols.available)
        ui.rounded(cols.start,cy-6,w,12,(*color,1.),2)
        ui.hit(cols.start,ry,w,ui.rh,'fx_color',ob.name,row.path)
    else:
        text,known=caption(row)
        w=min(max(90,cols.available*.92),cols.available)
        token=('fx_pick',ob.name,row.path)
        ui.rounded(cols.start,cy-8,w,16,'hover' if ui.hot==token else 'field',2)
        ui.txt(cols.start+6,cy-5,text,'field_text' if known else 'muted',12,w-24,literal=True)
        ax=cols.start+w-9
        ui.line([(ax-3,cy+2),(ax,cy-1),(ax+3,cy+2)],'field_text',1.05)
        ui.hit(cols.start,ry,w,ui.rh,*token)
    return match

def draw_more(view,ui,ob,c,ry,y):
    base,opened=c
    cols=ui.cols
    start=min(cols.label-13,max(24,cols.start-78))
    ui.arrow(start-13,opened)
    ui.txt(start,y+8,'收起更多参数' if opened else '更多参数','muted',12,ui.L-start-8)
    ui.hit(start-23,ry,ui.L-start+23,ui.rh,'fx_more',ob.name,base)


# ---- clicks and menus

def press(view,ctx,args,e):
    if args[0]=='fx_text':
        from . import text_ui
        text_ui.press(view,ctx,args)
        return
    op,name,path,*rest=args
    from . import text_anim
    ob=ctx.scene.objects.get(name)
    if not ob:return
    view.obj=name
    if name not in view.layers:view.apply_layer_selection(ctx,[name])
    if op=='fx_open':
        mod=ob.path_resolve(path)
        want=folded(view,ob,mod,len(listing(ob)))
        for n in view.targets(ctx,name):view.fx_open[(n,path)]=want
        return
    if op=='fx_more':
        view.fx_more^={(name,path)}
        return
    if op=='fx_label':return
    try:
        if op=='fx_toggle':toggle(view,ctx,ob,path)
        elif op=='fx_bool':assign(view,ctx,name,path,rest[0],not read(locate(ob,path),rest[0]))
        elif op=='fx_pick':
            writable(ob)
            row=locate(ob,path)
            row.options=text_anim.choices(row.mod,row.item.identifier) if text_anim.is_ours(row.mod) else None
            pick(view,ctx,ob,row)
        elif op=='fx_color':
            writable(ob)
            PM_PT_effect_color.target=name,path
            bpy.ops.wm.call_panel('INVOKE_DEFAULT',name='PM_PT_effect_color',keep_open=True)
    except (ValueError,RuntimeError,TypeError) as exc:view.say(str(exc))

def toggle(view,ctx,ob,base):
    writable(ob)
    mod=ob.path_resolve(base)
    want=not mod.show_viewport
    for name in dict.fromkeys([ob.name,*view.targets(ctx,ob.name,True)]):
        other=ctx.scene.objects[name]
        try:twin=other.path_resolve(base)
        except ValueError:continue
        if twin.type==mod.type:twin.show_viewport=twin.show_render=want
    finish(view,ctx,'开关效果')

def choices(ctx,ob,row):
    """(value to store, label) for a picker."""
    if getattr(row,'options',None):return [(v,language.native(v)) for v in row.options]
    if row.kind=='enum':return [(e.identifier,say(e.name,row.prop.translation_context)) for e in row.prop.enum_items if e.identifier]
    none=('',language.native('不使用'))
    if row.kind=='group':return [none,*((g.name,g.name) for g in getattr(ob,'vertex_groups',()))]
    if row.kind=='uv':return [none,*((u.name,u.name) for u in getattr(ob.data,'uv_layers',()))]
    kind=row.prop.fixed_type.identifier
    items=ctx.scene.objects if kind=='Object' else getattr(bpy.data,IDS[kind])
    want={t for t,known in ASKS.items() if (row.mod.type,row.attr) in known}
    return [none,*((i.name,i.name) for i in items if i!=ob and not (kind=='Object' and want and i.type not in want))]

def pick(view,ctx,ob,row):
    now=getattr(row.holder,row.attr)
    now=now.name if isinstance(now,bpy.types.ID) else now or ''
    options=choices(ctx,ob,row)
    def draw(menu,context):
        for value,label in options:
            menu.layout.operator('pm.command',text=label,icon='CHECKMARK' if value==now else 'NONE').cmd='fxset:'+json.dumps([ob.name,row.path,value])
        if len(options)==1:menu.layout.label(text='没有可选的内容')
    view.open_menu(draw)

def menu(view,ctx,name,path,row=False):
    from . import text_anim,text_ui
    if path.startswith('text:'):
        text_ui.menu(view,ctx,name,path)
        return
    ob=ctx.scene.objects.get(name)
    if not ob:return
    base,_=split_path(path)
    try:mod=ob.path_resolve(base)
    except ValueError:return
    if text_anim.is_ours(mod):
        text_ui.setting_menu(view,ctx,ob,locate(ob,path))
        return
    mods=listing(ob)
    def draw(menu,context):
        def item(label,*cmd,icon='NONE'):
            menu.layout.operator('pm.command',text=label,icon=icon).cmd='fx:'+json.dumps(cmd)
        if row:
            here=locate(ob,path)
            if here.prop.is_animatable:item('添加关键帧','key',name,path)
            if not tracks(ob,path):item('恢复默认值','reset',name,path)
            menu.layout.separator()
        item('停用效果' if mod.show_viewport else '启用效果','toggle',name,base)
        same=[m for m in mods if isinstance(m,bpy.types.ShaderFx)==isinstance(mod,bpy.types.ShaderFx)]
        at=next((i for i,m in enumerate(same) if m.name==mod.name),0)
        if at:item('上移','up',name,base)
        if at+1<len(same):item('下移','down',name,base)
        item('整个效果恢复默认','reset_all',name,base)
        menu.layout.separator()
        item('添加效果…','search')
        item('删除效果','delete',name,base)
    view.set_divider_cursor(False)
    view.open_menu(draw)

def default(row):
    item=getattr(row,'item',None)
    if item is not None:
        value=getattr(item,'default_value',None)
        if row.kind in ('number','bool','color','enum') and value is not None:return tuple(value) if row.size else value
        return None
    p=row.prop
    if row.kind in ('number','bool','color'):return tuple(p.default_array) if row.size else p.default
    return p.default if row.kind=='enum' else None

def reset(row):
    value=default(row)
    if value is None:return
    setattr(row.holder,row.attr,value)

def command(view,ctx,text):
    op,*rest=json.loads(text)
    if op=='search':
        from . import effect_menu
        effect_menu.show(view,ctx)
        return
    if op=='text':
        from . import text_ui
        view.menu_open=False
        try:text_ui.command(view,ctx,*rest)
        except (ValueError,RuntimeError,TypeError) as exc:view.say(str(exc))
        return
    name,path=rest
    ob=ctx.scene.objects.get(name)
    if not ob:return
    try:
        writable(ob)
        if op=='key':
            view.layer_edit('default_key',name,value='~'+path)
            return
        if op=='toggle':
            toggle(view,ctx,ob,path)
            return
        if op=='reset':
            reset(locate(ob,path))
            finish(view,ctx,'恢复默认值')
            return
        mod=ob.path_resolve(path)
        if op=='reset_all':
            for row in settings(mod):
                if not tracks(ob,row.path):reset(row)
            finish(view,ctx,'恢复默认值')
        elif op=='delete':
            drop(ob,mod)
            finish(view,ctx,'删除效果')
        elif op in ('up','down'):
            stack=ob.shader_effects if isinstance(mod,bpy.types.ShaderFx) else ob.modifiers
            names=[m.name for m in stack]
            shown=[m.name for m in listing(ob) if m.name in names]
            at=shown.index(mod.name)+(-1 if op=='up' else 1)
            if 0<=at<len(shown):
                if isinstance(mod,bpy.types.ShaderFx):
                    with ctx.temp_override(object=ob):
                        bpy.ops.object.shaderfx_move_to_index(shaderfx=mod.name,index=names.index(shown[at]))
                else:stack.move(names.index(mod.name),names.index(shown[at]))
                finish(view,ctx,'调整效果顺序')
    except (ValueError,RuntimeError,TypeError) as exc:view.say(str(exc))

def drop(ob,mod):
    from . import curves
    base=base_path(mod)+'.'
    ad=ob.animation_data
    if ad:
        for fc in [c for c in curves(ob) if c.data_path.startswith(base)]:
            remove_curve(ob,fc)
        for fc in [c for c in ad.drivers if c.data_path.startswith(base)]:ad.drivers.remove(fc)
    (ob.shader_effects if isinstance(mod,bpy.types.ShaderFx) else ob.modifiers).remove(mod)

def remove_curve(ob,fc):
    ad=ob.animation_data
    for layer in ad.action.layers:
        for strip in layer.strips:
            bag=strip.channelbag(ad.action_slot)
            if bag and any(c==fc for c in bag.fcurves):
                bag.fcurves.remove(fc)
                return


class PM_PT_effect_color(bpy.types.Panel):
    bl_label='颜色'
    bl_space_type='DOPESHEET_EDITOR'
    bl_region_type='WINDOW'
    bl_options={'INSTANCED'}
    bl_ui_units_x=10
    target=('','')
    def draw(self,ctx):
        ob=ctx.scene.objects.get(self.target[0])
        try:row=locate(ob,self.target[1])
        except (ValueError,AttributeError):return
        self.layout.template_color_picker(row.holder,row.attr,value_slider=True)
        self.layout.prop(row.holder,row.attr,text='')


# ---- the search box

def recent(ctx):
    from . import layout_setting
    try:return [k for k in json.loads(layout_setting(ctx.preferences,'fx_recent') or '[]') if isinstance(k,str)]
    except ValueError:return []

def remember(ctx,entry):
    from . import layout_setting
    layout_setting(ctx.preferences,'fx_recent',json.dumps([entry.key,*(k for k in recent(ctx) if k!=entry.key)][:8]))

def apply(view,ctx,objects,entry,say=None):
    """Add an effect. view is the timeline, or None when it is not running."""
    from . import layout_setting,text_ui
    say=say or view.say
    if text_ui.is_text(entry):
        text_ui.apply(view,ctx,objects,entry,say)
        return
    if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
    made=[]
    try:
        for ob in objects:
            if fits(entry,ob):made.append((ob,add(ob,entry)))
    except (ValueError,RuntimeError,OSError) as exc:
        for ob,mod in made:drop(ob,mod)
        say(str(exc))
        return
    if not made:
        say('这个图层不能使用此效果')
        return
    remember(ctx,entry)
    left=len(objects)-len(made)
    if left:say(f'已加到 {len(made)} 个图层，{left} 个不支持此效果')
    if not view:
        bpy.ops.ed.undo_push(message='PotatoKey · '+language.native('添加效果'))
        return
    for ob,mod in made:
        name=ob.name
        # A closed layer opens to its effects only. An open one keeps its rows.
        if name not in view.opened or view.filt.get(name):view.filt[name]=frozenset({('#','E')})
        view.opened.add(name)
        view.fx_open[(name,base_path(mod))]=True
        view.sections_closed={k for k in view.sections_closed if k[:2]!=(name,CATEGORY)}
    ob,mod=next(((o,m) for o,m in made if o.name==view.obj),made[-1])
    view.obj=ob.name
    view.fx_reveal=ob.name,base_path(mod)
    finish(view,ctx,'添加效果')


def register():
    bpy.utils.register_class(PM_PT_effect_color)
    bpy.app.handlers.depsgraph_update_post.append(watch)

def unregister():
    if watch in bpy.app.handlers.depsgraph_update_post:bpy.app.handlers.depsgraph_update_post.remove(watch)
    bpy.utils.unregister_class(PM_PT_effect_color)
    for cached in (dictionary,chinese,table,specs):cached.cache_clear()
