"""After Effects text animators as one node group per text layer.

The layer stays a Blender text object. Its words and font settings are mirrored
into the node group, which lays the characters out and moves them one by one.
Animators, selectors and their settings live in the group interface, so they are
ordinary keyframeable modifier inputs and the file renders without this add-on.

The formulas were measured against After Effects 2026 (MotionQA/text*).
"""
import bpy, json, math

from .text_build import KERN,REACH,PLAIN,FADE,TINT,SHARE,HSB,EDGE,SLOT,UNITS,BASIS,MODES,SHAPES,TRACK,RANGE,CELL,GROUPING,ORDER

SPEC='_pm_text'          # What the group interface means, as JSON on the tree.
SHOWN='_pm_text_shown'   # Which of the keyed words the text object holds. Kept beside them, so undo treats both alike.
NAME='文字动画'


# key: (label, English, socket, default, subtype, low, high)
F,V,C,I,B,M='Float','Vector','Color','Int','Bool','Menu'
PROPS={
 'anchor':('锚点','Anchor Point',V,(0,0,0),'TRANSLATION',None,None),
 'position':('位置','Position',V,(0,0,0),'TRANSLATION',None,None),
 'scale':('缩放','Scale',V,(100,100,100),'PERCENTAGE',None,None),
 'skew':('倾斜','Skew',F,0.,'ANGLE',-math.radians(85),math.radians(85)),
 'skew_axis':('倾斜轴','Skew Axis',F,0.,'ANGLE',None,None),
 'rotation':('旋转','Rotation',V,(0,0,0),'EULER',None,None),
 'opacity':('不透明度','Opacity',F,100.,'PERCENTAGE',0,100),
 'fill_color':('填充颜色','Fill Color',C,(1,.05,.03,1),'',None,None),
 'fill_hue':('填充色相','Fill Hue',F,0.,'ANGLE',None,None),
 'fill_sat':('填充饱和度','Fill Saturation',F,0.,'PERCENTAGE',-100,100),
 'fill_val':('填充亮度','Fill Brightness',F,0.,'PERCENTAGE',-100,100),
 'fill_opacity':('填充不透明度','Fill Opacity',F,100.,'PERCENTAGE',0,100),
 'stroke_color':('描边颜色','Stroke Color',C,(1,.05,.03,1),'',None,None),
 'stroke_hue':('描边色相','Stroke Hue',F,0.,'ANGLE',None,None),
 'stroke_sat':('描边饱和度','Stroke Saturation',F,0.,'PERCENTAGE',-100,100),
 'stroke_val':('描边亮度','Stroke Brightness',F,0.,'PERCENTAGE',-100,100),
 'stroke_opacity':('描边不透明度','Stroke Opacity',F,100.,'PERCENTAGE',0,100),
 'stroke_width':('描边宽度','Stroke Width',F,0.,'DISTANCE',None,None),
 'line_anchor':('行锚点','Line Anchor',F,50.,'PERCENTAGE',0,100),
 'track_type':('字距类型','Track Type',M,TRACK,'',None,None),
 'track':('字符间距大小','Tracking Amount',F,0.,'DISTANCE',None,None),
 'line_spacing':('行距','Line Spacing',V,(0,0,0),'TRANSLATION',None,None),
 'char_align':('字符对齐方式','Character Alignment',M,CELL,'',None,None),
 'char_range':('字符范围','Character Range',M,RANGE,'',None,None),
 'char_value':('字符值','Character Value',F,65.,'',0,65535),
 'char_offset':('字符位移','Character Offset',F,0.,'',-65535,65535),
}
# Settings that only make sense together with another one.
FRIENDS={'skew_axis':'skew','track_type':'track','char_align':('char_offset','char_value'),'char_range':('char_offset','char_value')}
ALONG={'skew':('skew','skew_axis'),'track':('track_type','track'),'char_offset':('char_align','char_range','char_offset'),
       'char_value':('char_align','char_range','char_value'),
       'all':('anchor','position','scale','skew','skew_axis','rotation','opacity')}
SELECTORS={
 'range':('范围选择器','Range Selector',{
  'start':('起始','Start',F,0.,'PERCENTAGE',0,100),
  'end':('结束','End',F,100.,'PERCENTAGE',0,100),
  'offset':('偏移','Offset',F,0.,'PERCENTAGE',-100,100),
  'istart':('起始','Start',F,0.,'',None,None),
  'iend':('结束','End',F,0.,'',None,None),
  'ioffset':('偏移','Offset',F,0.,'',None,None),
  'units':('单位','Units',M,UNITS,'',None,None),
  'on':('依据','Based On',M,BASIS,'',None,None),
  'mode':('模式','Mode',M,MODES,'',None,None),
  'amount':('数量','Amount',F,100.,'PERCENTAGE',-100,100),
  'shape':('形状','Shape',M,SHAPES,'',None,None),
  'smooth':('平滑度','Smoothness',F,100.,'PERCENTAGE',0,100),
  'high':('缓和高','Ease High',F,0.,'PERCENTAGE',-100,100),
  'low':('缓和低','Ease Low',F,0.,'PERCENTAGE',-100,100),
  'random':('随机排序','Randomize Order',B,False,'',None,None),
  'seed':('随机植入','Random Seed',I,0,'',0,10000)}),
 'wiggly':('摆动选择器','Wiggly Selector',{
  'mode':('模式','Mode',M,MODES,'',None,None),
  'max':('最大量','Max Amount',F,100.,'PERCENTAGE',-100,100),
  'min':('最小量','Min Amount',F,-100.,'PERCENTAGE',-100,100),
  'on':('依据','Based On',M,BASIS,'',None,None),
  'freq':('摇摆/秒','Wiggles/Second',F,2.,'',None,None),
  'corr':('关联','Correlation',F,50.,'PERCENTAGE',0,100),
  'tphase':('时间相位','Temporal Phase',F,0.,'ANGLE',None,None),
  'sphase':('空间相位','Spatial Phase',F,0.,'ANGLE',None,None),
  'lock':('锁定维度','Lock Dimensions',B,False,'',None,None),
  'seed':('随机植入','Random Seed',I,0,'',0,10000)}),
 'expression':('表达式选择器','Expression Selector',{
  'on':('依据','Based On',M,BASIS,'',None,None)}),
}
MAIN={'range':('start','end','offset','istart','iend','ioffset'),'wiggly':('max','min','freq','corr'),'expression':('on',)}
MORE={
 'group':('锚点分组','Anchor Point Grouping',M,GROUPING,'',None,None),
 'group_x':('分组对齐 X','Grouping Alignment X',F,0.,'PERCENTAGE',None,None),
 'group_y':('分组对齐 Y','Grouping Alignment Y',F,0.,'PERCENTAGE',None,None),
 'stroke':('描边','Stroke',F,0.,'DISTANCE',0,None),
 'stroke_color':('描边颜色','Stroke Color',C,(0,0,0,1),'',None,None),
 'order':('填充和描边','Fill & Stroke',M,ORDER,'',None,None),
}
PATH={
 'path':('路径','Path','Object',None,'',None,None),
 'reverse':('反转路径','Reverse Path',B,False,'',None,None),
 'upright':('垂直于路径','Perpendicular To Path',B,True,'',None,None),
 'force':('强制对齐','Force Alignment',B,False,'',None,None),
 'first':('首字边距','First Margin',F,0.,'DISTANCE',None,None),
 'last':('末字边距','Last Margin',F,0.,'DISTANCE',None,None),
}
STATE={'text':('源文本','Source Text',I,0,'',0,10000)}
# Mirrored from the text object. Never shown as settings.
MIRROR={
 'font':('Font',None),'size':(F,1.),'align_x':(M,('Left','Center','Right','Justify','Flush')),
 'align_y':(M,('Top Baseline','Top','Middle','Bottom Baseline','Bottom')),
 'side':(F,0.),'char':(F,1.),'word':(F,1.),'line':(F,1.),'width':(F,0.),'height':(F,0.),
 'overflow':(M,('Overflow','Scale To Fit','Truncate')),'shift':(V,(0,0,0)),'shear':(F,0.),'depth':(F,0.),
 'zero':(F,1/24),'fill_mat':('Material',None),'edge_mat':('Material',None),'slots':('String',''),'kern':('String',''),
}


# ---- finding things

def spec_of(tree):
    raw=tree.get(SPEC) if tree else None
    if not raw:return None
    try:return json.loads(raw)
    except ValueError:return None

def modifier(ob):
    if not ob or ob.type!='FONT':return None
    return next((m for m in ob.modifiers if m.type=='NODES' and m.node_group and SPEC in m.node_group),None)

def is_ours(mod):
    return bool(mod and getattr(mod,'type','')=='NODES' and mod.node_group and SPEC in mod.node_group)

def holder(mod,ident):
    return getattr(mod.properties.inputs,ident,None)

def value_path(mod,ident):
    return f'modifiers["{bpy.utils.escape_identifier(mod.name)}"].properties.inputs.{ident}.value'

def groups(spec):
    """Every settings table with the definitions it is made from."""
    yield 'text',spec['text'],STATE
    yield 'more',spec['more'],MORE
    yield 'path',spec['path'],PATH
    for a in spec['animators']:
        yield 'props',a['props'],PROPS
        for s in a['selectors']:yield 'selector',s['props'],SELECTORS[s['kind']][2]

def _find(spec,ident):
    for n,a in enumerate(spec['animators']):
        for k,i in a['props'].items():
            if i==ident:return (n,-1,k),PROPS[k],a['name']
        for m,s in enumerate(a['selectors']):
            for k,i in s['props'].items():
                if i==ident:return (n,m,s['kind'],k),SELECTORS[s['kind']][2][k],s['name']
    for name,known in (('text',STATE),('more',MORE),('path',PATH)):
        for k,i in spec[name].items():
            if i==ident:return (name,k),known[k],''
    return None,None,''

def home(mod,ident):
    """The animator or selector a setting belongs to."""
    return _find(spec_of(mod.node_group),ident)[2]

def pace(mod,item,unit):
    """What one pixel of dragging adds. Distances follow the size of the text."""
    if unit=='%':return .5
    if unit:return None
    if item.socket_type=='NodeSocketInt':return .1
    if item.subtype in ('TRANSLATION','DISTANCE'):return max(1e-5,mod.id_data.data.size*.005)
    return .05

def place(mod,path):return _find(spec_of(mod.node_group),path.rpartition('.inputs.')[2].partition('.')[0])[0]

def choices(mod,ident):
    known=_find(spec_of(mod.node_group),ident)[1]
    return known[3] if known and known[2]==M else None

def fresh():
    return {'version':1,'next':1,'fps':24.,'texts':[],'paints':[],'mirror':{},'text':{},'more':{},'path':{},'animators':[]}

def animator_of(spec,ident):
    return next((a for a in spec['animators'] if a['id']==ident),None)

def selector_of(spec,ident):
    return next(((a,s) for a in spec['animators'] for s in a['selectors'] if s['id']==ident),(None,None))


# ---- the interface

def _socket(tree,label,kind,default,subtype='',low=None,high=None,hidden=False,note=''):
    item=tree.interface.new_socket(label,in_out='INPUT',socket_type='NodeSocket'+kind)
    if subtype:item.subtype=subtype
    if kind==F or kind==I or kind==V:
        if low is not None:item.min_value=low
        if high is not None:item.max_value=high
    if kind not in (M,'Font','Material','Object','String') or kind=='String' and default:item.default_value=default
    if kind==M:item.description=note or subtype
    item.hide_in_modifier=hidden
    if note:item.description=note
    return item

def interface(tree,spec):
    """Create the inputs the settings ask for and remove the rest. Kept inputs keep their values."""
    face=tree.interface
    by={i.identifier:i for i in face.items_tree if i.item_type=='SOCKET' and i.in_out=='INPUT'}
    if not any(i.item_type=='SOCKET' and i.in_out=='OUTPUT' for i in face.items_tree):
        face.new_socket('Geometry',in_out='OUTPUT',socket_type='NodeSocketGeometry')
    if not spec.get('input'):
        spec['input']=face.new_socket('Geometry',in_out='INPUT',socket_type='NodeSocketGeometry').identifier
    used={spec['input']}
    made={}               # New inputs and what they start with.
    for key,(kind,default) in MIRROR.items():
        ident=spec['mirror'].get(key)
        if ident not in by:
            ident=spec['mirror'][key]=_socket(tree,'· '+key,kind,default,hidden=True).identifier
            if kind==F or kind==V:made[ident]=default
        used.add(ident)
    texts=spec['texts'] or [None]
    for k,ident in enumerate(texts):
        if ident not in by:texts[k]=_socket(tree,'· 文本 '+str(k+1),'String','',hidden=True).identifier
    spec['texts']=texts
    used.update(texts)
    for k,ident in enumerate(spec['paints']):
        if ident not in by:spec['paints'][k]=_socket(tree,'· 材质 '+str(k+2),'Material',None,hidden=True).identifier
    used.update(spec['paints'])
    for name,table,known in groups(spec):
        wanted=table if name in ('props','selector') else known
        for key in wanted:
            ident=table.get(key)
            if ident not in by:
                label,english,kind,default,subtype,low,high=known[key]
                item=_socket(tree,label,kind,default,subtype,low,high,note=english)
                ident=table[key]=item.identifier
                if default is not None:made[ident]=default[0] if kind==M else default
            used.add(ident)
    for item in [i for i in face.items_tree if i.item_type=='SOCKET' and i.in_out=='INPUT' and i.identifier not in used]:face.remove(item)
    _panels(tree,spec)
    return made

def _panels(tree,spec):
    """Panels only group the inputs in Blender's own modifier panel."""
    face=tree.interface
    top=[p for p in face.items_tree if p.item_type=='PANEL']
    for p in reversed(top):face.remove(p,move_content_to_parent=True)
    items={i.identifier:i for i in face.items_tree if i.item_type=='SOCKET' and i.in_out=='INPUT'}
    def panel(label,idents,parent=None):
        p=face.new_panel(label,default_closed=parent is not None)
        if parent:face.move_to_parent(p,parent,len(parent.interface_items))
        for n,ident in enumerate(idents):
            if ident in items:face.move_to_parent(items[ident],p,n)
        return p
    for a in spec['animators']:
        p=panel(a['name'],a['props'].values())
        for s in a['selectors']:panel(s['name'],s['props'].values(),p)
    panel('路径选项',spec['path'].values())
    panel('更多选项',spec['more'].values())


# ---- materials

def _group(name,build):
    tree=bpy.data.node_groups.get(name)
    if not tree or tree.library:
        tree=bpy.data.node_groups.new(name,'ShaderNodeTree')
        build(tree)
    return tree

def _color_group(tree):
    """Fill Color, Hue, Saturation and Brightness on top of whatever the material had."""
    tree.interface.new_socket('Color',in_out='INPUT',socket_type='NodeSocketColor')
    tree.interface.new_socket('Color',in_out='OUTPUT',socket_type='NodeSocketColor')
    def node(kind,x,**props):
        n=tree.nodes.new(kind)
        for k,v in props.items():setattr(n,k,v)
        n.location=(x*180,0)
        return n
    link=tree.links.new
    def power(socket,by,x):
        n=node('ShaderNodeGamma',x)
        link(socket,n.inputs[0])
        n.inputs[1].default_value=by
        return n.outputs[0]
    def math_(op,a,b,x,clamp=False):
        n=node('ShaderNodeMath',x,operation=op,use_clamp=clamp)
        for s,v in zip(n.inputs,(a,b)):
            if hasattr(v,'node'):link(v,s)
            else:s.default_value=v
        return n.outputs[0]
    source=node('NodeGroupInput',0).outputs[0]
    tint=node('ShaderNodeAttribute',0,attribute_name=TINT)
    share=node('ShaderNodeAttribute',0,attribute_name=SHARE)
    add=node('ShaderNodeAttribute',0,attribute_name=HSB)
    old=node('ShaderNodeVectorMath',2,operation='SCALE')
    link(power(source,1/2.2,1),old.inputs[0])
    link(math_('SUBTRACT',1.,share.outputs['Fac'],1),old.inputs['Scale'])
    both=node('ShaderNodeVectorMath',3,operation='ADD')
    link(old.outputs[0],both.inputs[0])
    link(tint.outputs['Vector'],both.inputs[1])
    part=node('ShaderNodeSeparateXYZ',1)
    link(add.outputs['Vector'],part.inputs[0])
    hsv=node('ShaderNodeSeparateColor',4,mode='HSV')
    link(both.outputs[0],hsv.inputs[0])
    out=node('ShaderNodeCombineColor',6,mode='HSV')
    link(math_('FLOORED_MODULO',math_('ADD',hsv.outputs[0],part.outputs[0],5),1.,5),out.inputs[0])
    link(math_('ADD',hsv.outputs[1],part.outputs[1],5,True),out.inputs[1])
    # Brighter than white stays that way unless something changes it.
    link(math_('MAXIMUM',math_('MINIMUM',math_('ADD',hsv.outputs[2],part.outputs[2],5),math_('MAXIMUM',hsv.outputs[2],1.,5),5),0.,5),out.inputs[2])
    link(power(out.outputs[0],2.2,7),node('NodeGroupOutput',8).inputs[0])

def _surface(tree):
    return next((n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output),None)

def _fade_in(tree,amount,shader,into):
    """Mix a shader with nothing."""
    mix=tree.nodes.new('ShaderNodeMixShader')
    clear=tree.nodes.new('ShaderNodeBsdfTransparent')
    base=into.node.location
    mix.location=(base.x,base.y+170)
    clear.location=(base.x-200,base.y+120)
    tree.links.new(amount,mix.inputs[0])
    tree.links.new(shader,mix.inputs[1])
    tree.links.new(clear.outputs[0],mix.inputs[2])
    tree.links.new(mix.outputs[0],into)
    return mix

def prepare(mat,color,fade):
    """Teach a material the attributes the animators write. Other objects look the same."""
    if not mat or mat.library or not mat.node_tree:return
    tree=mat.node_tree
    out=_surface(tree)
    if not out or not out.inputs['Surface'].is_linked:return
    if color:
        group=_group('PM · 文字颜色',_color_group)
        for n in list(tree.nodes):
            if not n.type.startswith(('BSDF_','EMISSION')):continue
            for name in ('Base Color','Emission Color','Color'):
                s=n.inputs.get(name)
                if not s or n.type=='BSDF_TRANSPARENT':continue
                before=s.links[0].from_socket if s.is_linked else None
                if before and before.node.type=='GROUP' and before.node.node_tree==group:continue
                g=tree.nodes.new('ShaderNodeGroup')
                g.node_tree=group
                g.location=(n.location.x-190,n.location.y-(80 if name=='Emission Color' else 0))
                if before:tree.links.new(before,g.inputs[0])
                else:g.inputs[0].default_value=s.default_value
                tree.links.new(g.outputs[0],s)
    if fade and not tree.nodes.get('PM · 文字显隐'):
        into=out.inputs['Surface']
        alpha=tree.nodes.get('PM · Alpha')
        if alpha and alpha.inputs[2].is_linked:into=alpha.inputs[2]
        read=tree.nodes.new('ShaderNodeAttribute')
        read.attribute_name=FADE
        read.location=(into.node.location.x-200,into.node.location.y+330)
        _fade_in(tree,read.outputs['Fac'],into.links[0].from_socket,into).name='PM · 文字显隐'

def edge_material(flat):
    """One outline material for flat text and one for lit text. The color comes with the letters."""
    name='PM · 文字描边'+('' if flat else ' 受光')
    mat=bpy.data.materials.get(name)
    if mat and not mat.library:return mat
    mat=bpy.data.materials.new(name)
    tree=mat.node_tree
    tree.nodes.clear()
    out=tree.nodes.new('ShaderNodeOutputMaterial')
    out.location.x=300
    read=tree.nodes.new('ShaderNodeAttribute')
    read.attribute_name=EDGE
    read.location.x=-300
    shader=tree.nodes.new('ShaderNodeEmission' if flat else 'ShaderNodeBsdfPrincipled')
    tree.links.new(read.outputs['Color'],shader.inputs[0])
    lost=tree.nodes.new('ShaderNodeMath')
    lost.operation='SUBTRACT'
    lost.inputs[0].default_value=1
    tree.links.new(read.outputs['Alpha'],lost.inputs[1])
    _fade_in(tree,lost.outputs[0],shader.outputs[0],out.inputs['Surface'])
    return mat

def is_flat(mat):
    tree=mat.node_tree if mat else None
    if not tree:return False
    kinds={n.type for n in tree.nodes}
    return 'EMISSION' in kinds and 'BSDF_PRINCIPLED' not in kinds

def dress(ob,spec):
    """Materials that can show what the animators change."""
    props={k for a in spec['animators'] for k in a['props']}
    color=bool(props&{'fill_color','fill_hue','fill_sat','fill_val'})
    fade=bool(props&{'opacity','fill_opacity'})
    if not color and not fade:return
    if not any(s.material for s in ob.material_slots) and not ob.data.library:
        mat=bpy.data.materials.new(ob.name)
        if ob.material_slots:ob.material_slots[0].material=mat
        else:ob.data.materials.append(mat)
    for slot in ob.material_slots:prepare(slot.material,color,fade)


# ---- the text object behind it

def _put(mod,ident,value):
    """Write only what changed: every write makes Blender evaluate the text again."""
    h=holder(mod,ident)
    if h is None:return False
    old=h.value
    if hasattr(old,'__len__') and not isinstance(old,str):
        if all(abs(a-b)<1e-7 for a,b in zip(old,value)):return False
    elif isinstance(old,float) and abs(old-value)<1e-7 or old==value:return False
    h.value=value
    return True

ALIGN_X={'LEFT':'Left','CENTER':'Center','RIGHT':'Right','JUSTIFY':'Justify','FLUSH':'Flush'}
ALIGN_Y={'TOP_BASELINE':'Top Baseline','TOP':'Top','CENTER':'Middle','BOTTOM_BASELINE':'Bottom Baseline','BOTTOM':'Bottom'}
OVERFLOW={'NONE':'Overflow','SCALE':'Scale To Fit','TRUNCATE':'Truncate'}

def sync(ob,mod=None,words=True,scene=None):
    """Copy the text object's own settings into its animation. True when something changed."""
    mod=mod or modifier(ob)
    if not mod:return False
    spec=spec_of(mod.node_group)
    if not spec or mod.node_group.library or not ob.is_editable:return False
    data,m=ob.data,spec['mirror']
    changed=False
    now=index_of(mod,spec,scene)
    body=data.body
    if words and data.get(SHOWN,now)==now and now<len(spec['texts']):
        changed|=_put(mod,spec['texts'][now],body)
    slots=[s.material for s in ob.material_slots]
    strange=spec.get('extras') is not None and any(ch not in PLAIN and ch not in '\n\t\u3000' and ch not in spec['extras'] for ch in body) and len(spec['extras'])<200
    if len(slots)-1>len(spec['paints']) or strange:
        mod=own(ob,mod)
        spec=spec_of(mod.node_group)
        while len(spec['paints'])<len(slots)-1:spec['paints'].append('')
        values=keep_menus(mod,spec)
        build(mod.node_group,spec,[holder(mod,t).value for t in spec['texts']])
        put_menus(mod,values)
        m=spec['mirror']
        changed=True
    box=data.text_boxes[0]
    fill=slots[0] if slots else None
    for key,value in dict(font=data.font,size=data.size,align_x=ALIGN_X[data.align_x],align_y=ALIGN_Y[data.align_y],side={'CENTER':.5,'RIGHT':1.}.get(data.align_x,0.),char=data.space_character,
            word=data.space_word,line=data.space_line,width=box.width,height=box.height,
            overflow=OVERFLOW[data.overflow] if box.width or box.height else 'Overflow',
            shift=(data.offset_x+box.x,data.offset_y+box.y,0.),shear=data.shear,depth=data.extrude,fill_mat=fill).items():
        changed|=_put(mod,m[key],value)
    for ident,mat in zip(spec['paints'],slots[1:]+[None]*len(spec['paints'])):changed|=_put(mod,ident,mat or fill)
    if spec['paints']:
        flags=data.body_format
        changed|=_put(mod,m['slots'],''.join(PLAIN[min(flags[i].material_index if i<len(flags) else 0,90)] for i in range(len(body))))
    if spec.get('kern'):changed|=_put(mod,m['kern'],kerning(ob,mod,spec))
    width=holder(mod,spec['more']['stroke'])
    if width.value>0 or any(c.data_path==value_path(mod,spec['more']['stroke']) for c in _curves(ob)):
        h=holder(mod,m['edge_mat'])
        if not h.value:
            h.value=edge_material(is_flat(fill))
            changed=True
    if changed:ob.update_tag()
    return changed

def kerning(ob,mod,spec):
    """The space after every letter of every text, as one string the nodes read numbers from."""
    from . import text_ae,text_kern
    font=ob.data.font
    ratio=text_ae._font(font)[1]
    texts=[holder(mod,i).value for i in spec['texts']]
    most=max(map(len,texts),default=0)
    out=''
    for text in texts:
        rows=text_kern.of(spec['kern'],text_ae._file(font),text)+[0.]*(most-len(text))
        out+=''.join(f'{max(-9,min(9,v/ratio)):0{KERN}.4f}' for v in rows)
    return out

def _curves(ob):
    from . import curves
    return list(curves(ob))

def _bag(ob):
    ad=ob.animation_data
    return next(b for layer in ad.action.layers for strip in layer.strips if (b:=strip.channelbag(ad.action_slot)))

def index_of(mod,spec,scene=None):
    """Which words belong to this frame. The input itself can lag behind its keys after an undo."""
    ident=spec['text'].get('text','')
    h=holder(mod,ident)
    now=h.value if h else 0
    if len(spec['texts'])>1:
        path=value_path(mod,ident)
        fc=next((c for c in _curves(mod.id_data) if c.data_path==path and c.keyframe_points and not c.mute),None)
        if fc:now=int(fc.evaluate((scene or bpy.context.scene).frame_current_final))
    return max(0,min(len(spec['texts'])-1,now))

def show_text(ob,mod,spec,scene=None):
    """Put the words of this moment into the text object, so editing starts from what is seen."""
    if len(spec['texts'])<2 or ob.mode=='EDIT':return
    now=index_of(mod,spec,scene)
    words=holder(mod,spec['texts'][now]).value
    if ob.data.body!=words:ob.data.body=words
    if ob.data.get(SHOWN)!=now:ob.data[SHOWN]=now


def build(tree,spec,texts):
    from . import text_build
    made=interface(tree,spec)
    text_build.fill(tree,spec,texts)
    tree[SPEC]=json.dumps(spec,ensure_ascii=False)
    return made


# ---- editing the setup

def own(ob,mod):
    """A duplicate layer shares the node group until one of them is rebuilt."""
    if mod.node_group.users>1:mod.node_group=mod.node_group.copy()
    return mod

def keep_menus(mod,spec):
    """Menu choices live on the nodes, which are about to be replaced."""
    out={}
    for _,table,known in groups(spec):
        for key,ident in table.items():
            h=holder(mod,ident) if known[key][2]==M else None
            if h is not None and h.value:out[ident]=h.value
    for key,(kind,_) in MIRROR.items():
        ident=spec['mirror'].get(key)
        h=holder(mod,ident) if ident and kind==M else None
        if h is not None and h.value:out[ident]=h.value
    return out

def put_menus(mod,values):
    for ident,value in values.items():
        h=holder(mod,ident)
        if h is not None and h.value!=value:
            try:h.value=value
            except TypeError:pass

def check(ob):
    if not ob or ob.type!='FONT':raise ValueError('文字动画只能加在文字图层上')
    if ob.library or not ob.is_editable:raise ValueError('链接图层不可编辑')
    if ob.mode=='EDIT':raise ValueError('请先退出文字编辑')

def edit(ob,change,words=True):
    """Change the setup of one layer and rebuild its nodes. Values and keyframes stay."""
    check(ob)
    mod=modifier(ob)
    scene=bpy.context.scene
    fps=scene.render.fps/scene.render.fps_base
    new=mod is None
    if new:
        tree=bpy.data.node_groups.new(NAME,'GeometryNodeTree')
        spec=fresh()
        spec['fps']=fps
        values={}
    else:
        own(ob,mod)
        tree=mod.node_group
        spec=spec_of(tree)
        values=keep_menus(mod,spec)
    before={i for _,t,_ in groups(spec) for i in t.values()}
    result=change(spec)
    while len(spec['paints'])<len(ob.material_slots)-1:spec['paints'].append('')
    texts=[holder(mod,t).value if holder(mod,t) else '' for t in spec['texts']] if mod else []
    made=build(tree,spec,texts or [ob.data.body])
    if new:
        mod=ob.modifiers.new(NAME,'NODES')
        mod.node_group=tree
        mod.show_in_editmode=False
        mod.show_expanded=False
        if ob.data.follow_curve:holder(mod,spec['path']['path']).value=ob.data.follow_curve
    # Inputs added to a modifier that is already there start empty, not at their default.
    for ident,value in made.items():holder(mod,ident).value=value
    put_menus(mod,values)
    if new:holder(mod,spec['mirror']['zero']).value=scene.frame_start/fps
    gone=before-{i for _,t,_ in groups(spec) for i in t.values()}
    if gone:
        from .effects import remove_curve
        paths={value_path(mod,i) for i in gone}
        for fc in [c for c in _curves(ob) if c.data_path in paths]:remove_curve(ob,fc)
    dress(ob,spec)
    sync(ob,mod,words or new)
    ob.update_tag()
    return result

def _next(spec):
    spec['next']+=1
    return spec['next']-1

def _names(spec,base):
    used={a['name'] for a in spec['animators']}|{s['name'] for a in spec['animators'] for s in a['selectors']}
    n=1
    while f'{base} {n}' in used:n+=1
    return f'{base} {n}'

def new_selector(spec,kind):
    return {'id':_next(spec),'kind':kind,'name':_names(spec,SELECTORS[kind][0]),'on':True,'props':dict.fromkeys(SELECTORS[kind][2],''),
            **({'code':''} if kind=='expression' else {})}

def add_animator(ob,props=(),selectors=('range',),name=None):
    def change(spec):
        a={'id':_next(spec),'name':name or _names(spec,'动画制作工具'),'on':True,'props':{},'selectors':[]}
        spec['animators'].append(a)
        for p in props:
            for key in ALONG.get(p,(p,)):a['props'][key]=''
        for kind in selectors:a['selectors'].append(new_selector(spec,kind))
        return a['id']
    ident=edit(ob,change)
    mod=modifier(ob)
    spec=spec_of(mod.node_group)
    for s in animator_of(spec,ident)['selectors']:
        if s['kind']=='range':holder(mod,s['props']['iend']).value=len(ob.data.body.replace('\n',''))
    return ident

def add_property(ob,animator,prop):
    def change(spec):
        a=animator_of(spec,animator)
        if not a:raise ValueError('动画制作工具已改变，请重试')
        for key in ALONG.get(prop,(prop,)):a['props'].setdefault(key,'')
    edit(ob,change)

def add_selector(ob,animator,kind):
    def change(spec):
        a=animator_of(spec,animator)
        if not a:raise ValueError('动画制作工具已改变，请重试')
        s=new_selector(spec,kind)
        a['selectors'].append(s)
        return s['id']
    ident=edit(ob,change)
    if kind=='range':
        mod=modifier(ob)
        _,s=selector_of(spec_of(mod.node_group),ident)
        holder(mod,s['props']['iend']).value=len(ob.data.body.replace('\n',''))
    return ident

def item_of(spec,ident):
    """(list it is in, the animator or selector)"""
    for a in spec['animators']:
        if a['id']==ident:return spec['animators'],a
        for s in a['selectors']:
            if s['id']==ident:return a['selectors'],s
    raise ValueError('动画制作工具已改变，请重试')

def remove(ob,ident):
    def change(spec):
        rows,x=item_of(spec,ident)
        rows.remove(x)
    edit(ob,change)

def remove_property(ob,animator,key):
    def change(spec):
        a=animator_of(spec,animator)
        a['props'].pop(key,None)
        for other,need in FRIENDS.items():
            if not any(n in a['props'] for n in ((need,) if isinstance(need,str) else need)):a['props'].pop(other,None)
    edit(ob,change)

def toggle(ob,ident):
    def change(spec):
        _,x=item_of(spec,ident)
        x['on']=not x.get('on',True)
    edit(ob,change)

def shift(ob,ident,by):
    def change(spec):
        rows,x=item_of(spec,ident)
        at=rows.index(x)
        rows.insert(max(0,min(len(rows)-1,at+by)),rows.pop(at))
    edit(ob,change)

def rename(ob,ident,name):
    name=name.strip()
    if not name:return
    def change(spec):item_of(spec,ident)[1]['name']=name[:60]
    edit(ob,change)

def set_code(ob,ident,code):
    def change(spec):item_of(spec,ident)[1]['code']=code
    edit(ob,change)

def duplicate(ob,ident):
    """A copy of an animator or selector with its values and keyframes."""
    pairs=[]
    def change(spec):
        rows,x=item_of(spec,ident)
        def twin(old,known):
            new=json.loads(json.dumps(old))
            new['id']=_next(spec)
            new['name']=_names(spec,re_base(old['name']))
            new['props']=dict.fromkeys(old['props'],'')
            pairs.append((dict(old['props']),new))
            return new
        new=twin(x,None)
        rows.insert(rows.index(x)+1,new)
        if 'selectors' in x:new['selectors']=[twin(s,None) for s in x['selectors']]
        return new['id']
    made=edit(ob,change)
    mod=modifier(ob)
    spec=spec_of(mod.node_group)
    for (old,new) in pairs:
        fresh_=item_of(spec,new['id'])[1]['props']
        for key,ident_ in old.items():
            holder(mod,fresh_[key]).value=holder(mod,ident_).value
            copy_curves(ob,value_path(mod,ident_),value_path(mod,fresh_[key]))
    return made

def re_base(name):
    head,_,tail=name.rpartition(' ')
    return head if tail.isdigit() and head else name

def copy_curves(ob,old,new):
    for fc in [c for c in _curves(ob) if c.data_path==old and c.keyframe_points]:
        keys=[(tuple(k.co),tuple(k.handle_left),tuple(k.handle_right),k.interpolation,k.handle_left_type,k.handle_right_type) for k in fc.keyframe_points]
        out=_bag(ob).fcurves.new(new,index=fc.array_index)
        out.keyframe_points.add(len(keys))
        for k,(co,a,b,mode,l,r) in zip(out.keyframe_points,keys):
            k.co,k.interpolation,k.handle_left_type,k.handle_right_type=co,mode,l,r
            k.handle_left,k.handle_right=a,b
        out.update()


# ---- source text over time

def key_text(ob,frame,words=None):
    """Remember these words from this frame on."""
    check(ob)
    words=ob.data.body if words is None else words
    mod=modifier(ob)
    if mod:
        spec=spec_of(mod.node_group)
        path=value_path(mod,spec['text']['text'])
        curve=next((c for c in _curves(ob) if c.data_path==path),None)
        here=curve and next((k for k in curve.keyframe_points if abs(k.co.x-frame)<.01),None)
    else:curve=here=None
    if here:
        n=int(round(here.co.y))
        holder(mod,spec['texts'][n]).value=words
    else:
        first=not curve
        def change(spec):
            if not first:spec['texts'].append('')
            return len(spec['texts'])-1 if spec['texts'] else 0
        n=edit(ob,change,first)
        mod=modifier(ob)
        spec=spec_of(mod.node_group)
        holder(mod,spec['texts'][n]).value=words
        h=holder(mod,spec['text']['text'])
        path=value_path(mod,spec['text']['text'])
        h.value=n
        ob.keyframe_insert(path,frame=frame)
        for fc in _curves(ob):
            if fc.data_path==path:
                for k in fc.keyframe_points:k.interpolation='CONSTANT'
    if ob.data.body!=words:ob.data.body=words
    ob.data[SHOWN]=n
    return n


# ---- keep both in step

_busy=False

@bpy.app.handlers.persistent
def follow(scene,graph):
    """The text object changed somewhere: words, font, size, material."""
    global _busy
    if _busy:return
    todo=set()
    datas=set()
    for u in graph.updates:
        x=u.id
        if isinstance(x,bpy.types.Object):
            if x.type=='FONT':todo.add(x.original)
        elif isinstance(x,bpy.types.TextCurve):datas.add(x.original)
    if datas:todo|={o for o in scene.objects if o.type=='FONT' and o.data in datas}
    if not todo:return
    _busy=True
    try:
        for ob in todo:
            if ob.mode=='EDIT':continue
            mod=modifier(ob)
            if mod:
                try:_retyped(scene,ob,mod) or sync(ob,mod,True,scene)
                except (ValueError,TypeError,AttributeError,KeyError,ReferenceError):continue
    finally:_busy=False

def _retyped(scene,ob,mod):
    """New words on a layer whose Source Text is keyed make a key here, like in AE."""
    spec=spec_of(mod.node_group)
    if not spec or mod.node_group.library:return False
    path=value_path(mod,spec['text']['text'])
    curve=next((c for c in _curves(ob) if c.data_path==path and c.keyframe_points),None)
    if not curve:return False
    now=index_of(mod,spec,scene)
    if ob.data.get(SHOWN,now)!=now:
        # An undo can bring back the keys but keep the words of the frame it was called on.
        show_text(ob,mod,spec,scene)
        return False
    if holder(mod,spec['texts'][now]).value==ob.data.body:return False
    key_text(ob,scene.frame_current)
    return True

@bpy.app.handlers.persistent
def frame(scene,graph=None):
    global _busy
    if _busy or bpy.app.is_job_running('RENDER'):return
    _busy=True
    try:
        for ob in scene.objects:
            if ob.type!='FONT':continue
            mod=modifier(ob)
            if mod and not mod.node_group.library:
                spec=spec_of(mod.node_group)
                if spec and len(spec['texts'])>1:show_text(ob,mod,spec,scene)
    except (ReferenceError,AttributeError,TypeError):pass
    finally:_busy=False

@bpy.app.handlers.persistent
def undone(scene=None,_=None):
    """Blender saves an undo step as soon as text is typed, before its key is made."""
    global _busy
    if _busy:return
    _busy=True
    try:
        for win in bpy.context.window_manager.windows:
            for ob in win.scene.objects:
                if ob.type!='FONT' or ob.mode=='EDIT':continue
                mod=modifier(ob)
                try:mod and (_retyped(win.scene,ob,mod) or sync(ob,mod,True,win.scene))
                except (ValueError,TypeError,AttributeError,KeyError,ReferenceError):continue
    finally:_busy=False

def register():
    bpy.app.handlers.depsgraph_update_post.append(follow)
    bpy.app.handlers.frame_change_post.append(frame)
    # Before the playhead goes back to where it was: the key belongs where the words were typed.
    for handlers in (bpy.app.handlers.undo_post,bpy.app.handlers.redo_post):handlers.insert(0,undone)

def unregister():
    for handlers,fn in ((bpy.app.handlers.depsgraph_update_post,follow),(bpy.app.handlers.frame_change_post,frame),
                        (bpy.app.handlers.undo_post,undone),(bpy.app.handlers.redo_post,undone)):
        if fn in handlers:handlers.remove(fn)
