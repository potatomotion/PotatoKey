"""Text animators in the timeline: rows, menus and ready-made animations."""
import json, math, re
from types import SimpleNamespace
import blf
import bpy
from . import effects,language
from . import text_anim as T

CATEGORY='文字'
PREFIX='TEXT_'

# id | Chinese | English | other words | pinyin
TABLE='''TYPE|打字机|Typewriter|逐字出现 打字|da-zi-ji zhu-zi-chu-xian da-zi
FADE|逐字淡入|Fade In by Character|渐显|zhu-zi-dan-ru jian-xian
RISE|逐字上浮|Rise In|上移|zhu-zi-shang-fu shang-yi
FALL|逐字落下|Drop In|掉落|zhu-zi-luo-xia diao-luo
WORDS|逐词出现|Words In|按词|zhu-ci-chu-xian an-ci
LINES|逐行滑入|Lines Slide In|按行|zhu-hang-hua-ru an-hang
SHRINK|逐字放大落定|Scale Down In|缩放|zhu-zi-fang-da-luo-ding suo-fang
SPREAD|字距展开|Tracking In|字间距|zi-ju-zhan-kai zi-jian-ju
RANDOM|随机淡入|Random Fade In|乱序|sui-ji-dan-ru luan-xu
DECODE|乱码解码|Decode|解密 黑客|luan-ma-jie-ma jie-mi hei-ke
FLIP|逐字翻转|Flip In|翻入|zhu-zi-fan-zhuan fan-ru
SWEEP|颜色扫过|Color Sweep|扫光 变色|yan-se-sao-guo sao-guang bian-se
WAVE|文字波浪|Text Wave|起伏|wen-zi-bo-lang qi-fu
JITTER|文字抖动|Text Jitter|摆动 晃动|wen-zi-dou-dong bai-dong huang-dong'''
PLAIN='''anchor|文字锚点|Text Anchor Point||wen-zi-mao-dian
position|文字位置|Text Position|位移|wen-zi-wei-zhi wei-yi
scale|文字缩放|Text Scale||wen-zi-suo-fang
skew|文字倾斜|Text Skew||wen-zi-qing-xie
rotation|文字旋转|Text Rotation||wen-zi-xuan-zhuan
opacity|文字不透明度|Text Opacity|透明|wen-zi-bu-tou-ming-du tou-ming
all|文字全部变换|All Text Transforms||wen-zi-quan-bu-bian-huan
fill_color|文字填充颜色|Text Fill Color|变色|wen-zi-tian-chong-yan-se bian-se
fill_hue|文字填充色相|Text Fill Hue||wen-zi-tian-chong-se-xiang
fill_sat|文字填充饱和度|Text Fill Saturation||wen-zi-tian-chong-bao-he-du
fill_val|文字填充亮度|Text Fill Brightness||wen-zi-tian-chong-liang-du
fill_opacity|文字填充不透明度|Text Fill Opacity||wen-zi-tian-chong-bu-tou-ming-du
stroke_color|文字描边颜色|Text Stroke Color||wen-zi-miao-bian-yan-se
stroke_hue|文字描边色相|Text Stroke Hue||wen-zi-miao-bian-se-xiang
stroke_sat|文字描边饱和度|Text Stroke Saturation||wen-zi-miao-bian-bao-he-du
stroke_val|文字描边亮度|Text Stroke Brightness||wen-zi-miao-bian-liang-du
stroke_opacity|文字描边不透明度|Text Stroke Opacity||wen-zi-miao-bian-bu-tou-ming-du
stroke_width|文字描边宽度|Text Stroke Width||wen-zi-miao-bian-kuan-du
track|字符间距|Tracking|字距|zi-fu-jian-ju zi-ju
line_anchor|行锚点|Line Anchor||hang-mao-dian
line_spacing|行距|Line Spacing||hang-ju
char_offset|字符位移|Character Offset|换字|zi-fu-wei-yi huan-zi
char_value|字符值|Character Value|换字|zi-fu-zhi huan-zi'''
# The Animate menu of After Effects. A tuple is a submenu.
MENU=('anchor','position','scale','skew','rotation','opacity','all',None,
      ('填充','Fill',('fill_color','fill_hue','fill_sat','fill_val','fill_opacity')),
      ('描边','Stroke',('stroke_color','stroke_hue','stroke_sat','stroke_val','stroke_opacity','stroke_width')),None,
      'track','line_anchor','line_spacing',None,'char_offset','char_value')

def entries():
    for raw,plain in ((TABLE,False),(PLAIN,True)):
        for row in raw.splitlines():
            key,zh,en,also,pinyin=row.split('|')
            yield SimpleNamespace(key=PREFIX+key,zh=zh,en=en,also=also.split(),pinyin=[p.split('-') for p in pinyin.split()],node=False,icon='FONT_DATA',text=True)

PRESETS=tuple(PREFIX+r.split('|')[0] for r in TABLE.splitlines())
SINGLES=tuple(PREFIX+r.split('|')[0] for r in PLAIN.splitlines())

def is_text(entry):return entry.key.startswith(PREFIX)
def english():return language.current(bpy.context)=='EN'
def word(zh):return language.native(zh)

def label_of(key):
    """AE's own name of an animator property."""
    if key=='all':return ('全部变换属性','All Transform Properties')[english()]
    return T.PROPS[key][english()]


# ---- ready-made animations

SOFT=(.28,0,0,1)         # The ease packaging work here usually gets.
EVEN=None

def preset(ob,key,frame,fps):
    """Add one animation that starts at this frame. Two keys, everything stays editable."""
    size=ob.data.size
    count=max(1,len(ob.data.body.replace('\n','')))
    second=fps
    def make(name,props,selector=None,keys=(),kind='range',more=None,code=None):
        a=T.add_animator(ob,[k for k in props],(kind,) if selector is not None else (),name=name)
        mod=T.modifier(ob)
        spec=T.spec_of(mod.node_group)
        own=T.animator_of(spec,a)
        for k,v in props.items():
            if v is not None:T.holder(mod,own['props'][k]).value=v
        table=dict(own['props'])
        if selector is not None:
            s=own['selectors'][0]
            for k,v in selector.items():T.holder(mod,s['props'][k]).value=v
            table.update(s['props'])
            if code:T.set_code(ob,s['id'],code)
        for k,v in (more or {}).items():T.holder(mod,spec['more'][k]).value=v
        for k,first,last,length,curve in keys:animate(ob,mod,table[k],first,last,frame,frame+max(1,round(length*second)),curve)
        return a
    title=next(r.split('|')[1+english()] for r in TABLE.splitlines() if r.startswith(key+'|'))
    # The window of a ramp slides over the text: everything selected, then nothing.
    pace=min(2.4,.7+count*.05)
    ramp=dict(shape='上斜坡')
    slide=(('offset',-100,100,pace,SOFT),)
    if key=='TYPE':make(title,dict(opacity=0),dict(smooth=0),(('start',0,100,max(.3,count*.08),EVEN),))
    elif key=='FADE':make(title,dict(opacity=0),ramp,slide)
    elif key=='RISE':make(title,dict(position=(0,-.55*size,0),opacity=0),ramp,slide)
    elif key=='FALL':make(title,dict(position=(0,.8*size,0),opacity=0),ramp,slide)
    elif key=='WORDS':make(title,dict(position=(0,-.35*size,0),scale=(60,60,100),opacity=0),dict(ramp,on='词'),slide,more=dict(group='词'))
    elif key=='LINES':make(title,dict(position=(-1.5*size,0,0),opacity=0),dict(ramp,on='行'),slide)
    elif key=='SHRINK':make(title,dict(scale=(320,320,100),opacity=0),ramp,slide)
    elif key=='SPREAD':make(title,dict(track=None,opacity=None),None,(('track',.6*size,0,1.2,SOFT),('opacity',0,100,.7,EVEN)))
    elif key=='RANDOM':make(title,dict(opacity=0),dict(random=True),(('start',0,100,pace,EVEN),))
    elif key=='DECODE':
        make(title,dict(char_offset=None),dict(smooth=0),(('start',0,100,pace*1.2,EVEN),('char_offset',count+24 if ob.data.body.isascii() else min(count+24,T.REACH),0,pace*1.2,EVEN)))
    elif key=='FLIP':make(title,dict(rotation=(math.radians(-95),0,0),opacity=0),ramp,slide)
    elif key=='SWEEP':make(title,dict(fill_color=None),dict(shape='三角形',start=0,end=60),(('offset',-60,100,pace,EVEN),))
    elif key=='WAVE':make(title,dict(position=(0,.18*size,0)),{},kind='expression',code='Math.sin(time*4 - textIndex*0.6)*100')
    elif key=='JITTER':make(title,dict(position=(.05*size,.05*size,0),rotation=(0,0,math.radians(5))),dict(freq=4,corr=0),kind='wiggly')

def animate(ob,mod,ident,first,last,a,b,curve):
    """Two keys and one curve between them."""
    h=T.holder(mod,ident)
    path=T.value_path(mod,ident)
    for value,frame in ((last,b),(first,a)):
        h.value=value
        ob.keyframe_insert(path,frame=frame)
    for fc in T._curves(ob):
        if fc.data_path!=path:continue
        ks=fc.keyframe_points
        p,q=ks[0],ks[-1]
        if not curve:
            for k in ks:k.interpolation='LINEAR'
            continue
        x1,y1,x2,y2=curve
        w,v=q.co.x-p.co.x,q.co.y-p.co.y
        p.interpolation=q.interpolation='BEZIER'
        p.handle_right_type=p.handle_left_type=q.handle_left_type=q.handle_right_type='FREE'
        p.handle_right=(p.co.x+x1*w,p.co.y+y1*v)
        p.handle_left=(p.co.x-w*.1,p.co.y)
        q.handle_left=(p.co.x+x2*w,p.co.y+y2*v)
        q.handle_right=(q.co.x+w*.1,q.co.y)
        fc.update()

def single(ob,key):
    """One animator with one property, like the Animate menu."""
    a=T.add_animator(ob,[key])
    if key.startswith('stroke'):edge(ob)
    return a

def edge(ob):
    """Stroke settings need an outline to be seen on."""
    mod=T.modifier(ob)
    h=T.holder(mod,T.spec_of(mod.node_group)['more']['stroke'])
    if h.value<=0:
        h.value=.03*ob.data.size
        T.sync(ob,mod)

def apply(view,ctx,objects,entry,say):
    """From the effect menu or the search: on every selected text layer."""
    if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
    texts=[o for o in objects if o.type=='FONT']
    if not texts:
        say('文字动画只能加在文字图层上')
        return
    key=entry.key[len(PREFIX):]
    scene=ctx.scene
    made=[]
    try:
        for ob in texts:
            effects.writable(ob)
            if key in T.PROPS or key=='all':single(ob,key)
            else:preset(ob,key,scene.frame_current,scene.render.fps/scene.render.fps_base)
            made.append(ob)
    except (ValueError,RuntimeError,TypeError) as exc:
        say(str(exc))
        if not made:return
    effects.remember(ctx,entry)
    left=len(objects)-len(made)
    if left:say(f'已加到 {len(made)} 个图层，{left} 个不支持此效果')
    if not view:
        bpy.ops.ed.undo_push(message='PotatoKey · '+language.native('添加文字动画'))
        return
    for ob in made:show(view,ob,T.spec_of(T.modifier(ob).node_group)['animators'][-1]['id'],ob==made[-1])
    effects.finish(view,ctx,'添加文字动画')

def show(view,ob,ident=None,focus=True):
    """Unfold the text rows of a layer."""
    name=ob.name
    if name not in view.opened or view.filt.get(name) and not text_filter(view.filt[name]):view.filt[name]=frozenset({('#','T')})
    view.opened.add(name)
    view.sections_closed={k for k in view.sections_closed if k[:2]!=(name,CATEGORY)}
    if ident is not None:view.fx_open[(name,path_of(ident))]=True
    if focus:
        view.obj=name
        if ident is not None:view.fx_reveal=name,path_of(ident)

def text_filter(filt):return isinstance(filt,frozenset) and ('#','T') in filt


# ---- rows

def path_of(ident):return f'text:{ident}'

def owns(ob,path):
    mod=T.modifier(ob)
    return bool(mod) and path.startswith(effects.base_path(mod)+'.')

def shown(ob):return ob.type=='FONT'

def state(ob):
    """What the rows show."""
    mod=T.modifier(ob)
    out=[ob.data.body]
    if mod:
        out+=[mod.node_group.get(T.SPEC),mod.show_viewport]
        for row in effects.settings(mod):
            raw=getattr(row.holder,row.attr)
            out.append(tuple(raw) if row.size else raw.name if isinstance(raw,bpy.types.ID) else raw)
    return tuple(out)

def is_open(view,ob,path,default=True):return view.fx_open.get((ob.name,path),default)

def rows(view,ob,channels):
    """-15 is a row drawn here, -13 a setting, 0 and up a keyed number."""
    mod=T.modifier(ob)
    by={}
    if mod:
        for ci,fc in enumerate(channels):by.setdefault(fc.data_path,[]).append((ci,fc))
    spec=T.spec_of(mod.node_group) if mod else None
    line=lambda kind,path='',indent=0,**k:(ob,-15,SimpleNamespace(kind=kind,path=path,indent=indent,**{'matches':[],'open':None,'on':None,'name':'',**k}))
    source=by.get(T.value_path(mod,spec['text']['text']),[]) if mod else []
    yield line('source','text:source',matches=source)
    if not mod:return
    known={r.item.identifier:r for r in effects.settings(mod)}
    def setting(ident,key,table):
        row=known.get(ident)
        if not row:return
        row.matches=match=by.get(row.path,[])
        if table[key][2]==T.M:row.options=table[key][3]
        if match and row.kind in ('number','color'):
            if row.kind=='color':yield ob,-13,row
            for ci,fc in match:
                view.fx_tokens.add((ob.name,fc.data_path,fc.array_index))
                yield ob,ci,(None,fc)
        else:yield ob,-13,row
    def table_rows(table,known_,keys):
        for k in keys:
            if k in table:yield from setting(table[k],k,known_)
    for a in spec['animators']:
        path=path_of(a['id'])
        opened=is_open(view,ob,path)
        yield line('animator',path,open=opened,on=a.get('on',True),name=a['name'],id=a['id'])
        if not opened:continue
        for s in a['selectors']:
            sub=path_of(s['id'])
            unfolded=is_open(view,ob,sub)
            yield line('selector',sub,1,open=unfolded,on=s.get('on',True),name=s['name'],id=s['id'])
            if not unfolded:continue
            table,settings_=s['props'],T.SELECTORS[s['kind']][2]
            if s['kind']=='expression':yield line('code',sub,1,id=s['id'],code=s.get('code') or '')
            main=T.MAIN[s['kind']]
            if s['kind']=='range':
                index=T.holder(mod,table['units']).value=='索引'
                main=main[3:] if index else main[:3]
            yield from table_rows(table,settings_,main)
            rest=[k for k in table if k not in T.MAIN[s['kind']]]
            if s['kind']=='range' and T.holder(mod,table['shape']).value!='正方形':
                rest=[k for k in rest if k!='smooth' or by.get(T.value_path(mod,table[k]))]
            if not rest:continue
            more=sub+':more'
            deep=is_open(view,ob,more,False)
            yield line('group',more,1,open=deep,name='高级')
            if deep:yield from table_rows(table,settings_,rest)
        yield from table_rows(a['props'],T.PROPS,T.PROPS)
    if not spec['animators'] and not any(by.get(T.value_path(mod,i)) for t in (spec['more'],spec['path']) for i in t.values()):
        if not T.holder(mod,spec['path']['path']).value and T.holder(mod,spec['more']['stroke']).value<=0:return
    for path,name,table,known_ in (('text:path','路径选项',spec['path'],T.PATH),('text:more','更多选项',spec['more'],T.MORE)):
        opened=is_open(view,ob,path,False)
        yield line('group',path,open=opened,name=name)
        if opened:yield from table_rows(table,known_,known_)

def button(ui,x,ry,y,label,token,ink=None):
    """A small text button that ends at x. Returns where it starts."""
    blf.size(ui.font,round(12*ui.unit))
    text=language.native(label)
    wide=blf.dimensions(ui.font,text)[0]/ui.unit+22
    left=x-wide
    hot=ui.hot==token
    ui.rounded(left,y+5,wide,16,'hover' if hot else 'field',3)
    ui.txt(left+7,y+8,text,'field_text',12,wide-12,literal=True)
    cx=x-8
    ui.line([(cx-2,y+16),(cx+1.5,y+13),(cx-2,y+10)],'field_text',1.05)
    ui.hit(left,ry,wide,ui.rh,*token)
    return left

def draw_section(view,ui,ob,ry,y):
    """The Animate button on the heading of the text rows."""
    button(ui,ui.L-8,ry,y,'动画',('fx_text',ob.name,'text:animate','menu'))

def draw(view,ui,ob,c,ry,y):
    """Returns the channels whose keys belong on this row."""
    cols=ui.cols
    cy=y+13
    base=min(cols.label-13,max(24,cols.start-78))
    if c.kind=='source':
        ui.txt(base,y+8,'源文本',ui.DIM,13,cols.start-base-4)
        here=any(abs(k.co.x-ui.frame)<.0001 for _,fc in c.matches for k in fc.keyframe_points)
        ui.stopwatch(base-13,cy,here)
        token=('fx_text',ob.name,c.path,'key')
        ui.hit(base-23,ry,20,ui.rh,*token)
        cx=cols.keys+1.5*cols.spacing
        if here:ui.timeline_key(cx,cy,'timeline_selected')
        else:ui.line([(cx-4.7,cy),(cx,cy+4.7),(cx+4.7,cy),(cx,cy-4.7),(cx-4.7,cy)],ui.DIM,1.3)
        ui.hit(cx-cols.spacing/2,ry,cols.spacing,ui.rh,*token)
        words(ui,ob,c,ry,cy,ob.data.body.replace('\n',' ↵ '),('fx_text',ob.name,c.path,'words'))
        return c.matches
    if c.kind=='code':
        from . import text_expr
        code=c.code or text_expr.DEFAULT
        trouble=text_expr.problem(code)
        ui.txt(base,y+8,'表达式','danger' if trouble else ui.DIM,13,cols.start-base-4)
        words(ui,ob,c,ry,cy,re.sub(r'\s+',' ',code),('fx_text',ob.name,c.path,'code'))
        return []
    left=cols.delta_heading+c.indent*12
    group=c.kind=='group'
    ui.box(left-22,ry,ui.L-left+22,ui.rh-1,'row')
    if c.kind=='animator':ui.box(left-22,ry,ui.L-left+22,1/ui.unit,'well')
    ui.arrow(left-12,c.open)
    ui.hit(left-22,ry,ui.L-left+22,ui.rh,'fx_text',ob.name,c.path,'open')
    end=ui.L-10
    if c.on is not None:
        x=ui.L-17
        effects.checkbox(ui,x,cy,c.on)
        ui.hit(x-11,ry,24,ui.rh,'fx_text',ob.name,c.path,'toggle')
        end=x-14
    if c.kind=='animator':end=button(ui,end,ry,y,'添加',('fx_text',ob.name,c.path,'menu'))-4
    ink='muted' if c.on is False or group else 'layer_text' if c.kind=='animator' else ui.FG
    ui.txt(left,y+8,c.name if not group else language.native(c.name),ink,13 if not group else 12,end-left-4,literal=True)
    return []

def words(ui,ob,c,ry,cy,text,token):
    cols=ui.cols
    w=max(40,cols.available*.96)
    ui.rounded(cols.start,cy-8,w,16,'hover' if ui.hot==token else 'field',2)
    ui.txt(cols.start+6,cy-5,text,'field_text',12,w-10,literal=True)
    ui.hit(cols.start,ry,w,ui.rh,*token)


# ---- clicks

target=('',None)

def ident_of(path):
    part=path.split(':')[1]
    return int(part) if part.isdigit() else part

def press(view,ctx,args):
    global target
    _,name,path,action=args
    ob=ctx.scene.objects.get(name)
    if not ob:return
    view.obj=name
    if name not in view.layers:view.apply_layer_selection(ctx,[name])
    if action=='open':
        default=not (path.endswith(':more') or path in ('text:path','text:more'))
        view.fx_open[(name,path)]=not is_open(view,ob,path,default)
        return
    try:
        effects.writable(ob)
        if ctx.screen.is_animation_playing:bpy.ops.screen.animation_cancel(restore_frame=False)
        target=name,path
        if action=='menu':call(view,'PM_MT_text_animate' if path=='text:animate' else 'PM_MT_text_add')
        elif action=='toggle':
            T.toggle(ob,ident_of(path))
            effects.finish(view,ctx,'开关文字动画')
        elif action=='key':
            key_source(ob,ctx.scene.frame_current)
            effects.finish(view,ctx,'源文本关键帧')
        elif action=='words':panel('PM_PT_text_words')
        elif action=='code':
            _,s=T.selector_of(T.spec_of(T.modifier(ob).node_group),ident_of(path))
            from . import text_expr
            wm=ctx.window_manager
            prefill(wm,'pm_text_code',s.get('code') or text_expr.DEFAULT)
            panel('PM_PT_text_code')
    except (ValueError,RuntimeError,TypeError) as exc:view.say(str(exc))

quiet=False      # A field is being filled in by the add-on, not typed in

def prefill(wm,key,text):
    global quiet
    quiet=True
    try:setattr(wm,key,text)
    finally:quiet=False

def panel(name):bpy.ops.wm.call_panel('INVOKE_DEFAULT',name=name,keep_open=True)

def call(view,name):
    view.popup=None
    view.menu_open=True
    view.set_divider_cursor(False)
    view.area.tag_redraw()
    bpy.ops.wm.call_menu('INVOKE_DEFAULT',name=name)

def key_source(ob,frame):
    """The key button of Source Text: add one here, or take it away."""
    mod=T.modifier(ob)
    if mod:
        path=T.value_path(mod,T.spec_of(mod.node_group)['text']['text'])
        fc=next((c for c in T._curves(ob) if c.data_path==path),None)
        here=fc and next((k for k in fc.keyframe_points if abs(k.co.x-frame)<.01),None)
        if here:
            if len(fc.keyframe_points)==1:effects.remove_curve(ob,fc)
            else:fc.keyframe_points.remove(here)
            return
    T.key_text(ob,frame)

def menu(view,ctx,name,path):
    """Right click on a heading."""
    ob=ctx.scene.objects.get(name)
    if not ob:return
    mod=T.modifier(ob)
    ident=ident_of(path)
    if ident=='animate' or ident=='source' or not isinstance(ident,int) or path.endswith(':more'):
        if not mod:return
        def draw(menu_,context):
            menu_.layout.operator('pm.command',text='移除全部文字动画').cmd='fx:'+json.dumps(['text','clear',name,path])
        view.open_menu(draw)
        return
    spec=T.spec_of(mod.node_group)
    try:rows_,x=T.item_of(spec,ident)
    except ValueError:return
    at=rows_.index(x)
    def draw(menu_,context):
        def item(label,op):menu_.layout.operator('pm.command',text=label).cmd='fx:'+json.dumps(['text',op,name,path])
        item('停用' if x.get('on',True) else '启用','toggle')
        item('复制一份','duplicate')
        item('重命名…','rename')
        if at:item('上移','up')
        if at+1<len(rows_):item('下移','down')
        menu_.layout.separator()
        item('删除','delete')
    view.set_divider_cursor(False)
    view.open_menu(draw)

def setting_menu(view,ctx,ob,row):
    """Right click on one setting."""
    spec=T.spec_of(row.mod.node_group)
    ident=row.item.identifier
    owner=next((a for a in spec['animators'] if ident in a['props'].values()),None)
    def draw(menu_,context):
        def item(label,*cmd):menu_.layout.operator('pm.command',text=label).cmd='fx:'+json.dumps(cmd)
        if row.prop.is_animatable:item('添加关键帧','key',ob.name,row.path)
        if not effects.tracks(ob,row.path):item('恢复默认值','reset',ob.name,row.path)
        if owner:
            menu_.layout.separator()
            item('删除这个属性','text','drop',ob.name,f'text:{owner["id"]}:{next(k for k,v in owner["props"].items() if v==ident)}')
    view.set_divider_cursor(False)
    view.open_menu(draw)

def command(view,ctx,op,name,path):
    ob=ctx.scene.objects.get(name)
    if not ob:return
    effects.writable(ob)
    if op=='animate':
        a=single(ob,path)
        show(view,ob,a)
        effects.finish(view,ctx,'添加文字动画')
        return
    if op=='clear':
        mod=T.modifier(ob)
        effects.drop(ob,mod)
        effects.finish(view,ctx,'移除文字动画')
        return
    ident=ident_of(path)
    if op=='drop':
        T.remove_property(ob,ident,path.split(':')[2])
        effects.finish(view,ctx,'删除属性')
    elif op=='toggle':
        T.toggle(ob,ident)
        effects.finish(view,ctx,'开关文字动画')
    elif op=='duplicate':
        view.fx_reveal=name,path_of(T.duplicate(ob,ident))
        effects.finish(view,ctx,'复制文字动画')
    elif op in ('up','down'):
        T.shift(ob,ident,-1 if op=='up' else 1)
        effects.finish(view,ctx,'调整顺序')
    elif op=='delete':
        T.remove(ob,ident)
        effects.finish(view,ctx,'删除文字动画')
    elif op=='rename':
        global target
        target=name,path
        prefill(ctx.window_manager,'pm_text_name',T.item_of(T.spec_of(T.modifier(ob).node_group),ident)[1]['name'])
        panel('PM_PT_text_name')
    elif op.startswith('add_'):
        add(view,ctx,ob,ident,op[4:])

def add(view,ctx,ob,ident,what):
    if what in T.SELECTORS:view.fx_reveal=ob.name,path_of(T.add_selector(ob,ident,what))
    else:
        T.add_property(ob,ident,what)
        if what.startswith('stroke'):edge(ob)
        view.fx_open[(ob.name,path_of(ident))]=True
    effects.finish(view,ctx,'添加文字动画')


# ---- menus and small panels

def chosen(ctx):
    ob=ctx.scene.objects.get(target[0])
    return ob if ob and ob.type=='FONT' else None

def fill(layout,items,op,name,path):
    for x in items:
        if x is None:layout.separator()
        elif isinstance(x,tuple):layout.menu('PM_MT_text_'+x[1].lower()+('' if op=='animate' else '_add'),text=x[english()],translate=False)
        else:
            cmd=['text','animate',name,x] if op=='animate' else ['text','add_'+x,name,path]
            layout.operator('pm.command',text=label_of(x),translate=False).cmd='fx:'+json.dumps(cmd)

class PM_MT_text_animate(bpy.types.Menu):
    bl_idname='PM_MT_text_animate'
    bl_label=''
    def draw(self,ctx):
        ob=chosen(ctx)
        if not ob:return
        layout=self.layout
        layout.menu('PM_MT_text_presets',text=('预设动画','Presets')[english()],translate=False,icon='PRESET')
        layout.separator()
        fill(layout,MENU,'animate',*target)

class PM_MT_text_presets(bpy.types.Menu):
    bl_idname='PM_MT_text_presets'
    bl_label=''
    def draw(self,ctx):
        for e in entries():
            if e.key in PRESETS:self.layout.operator('pm.command',text=(e.zh,e.en)[english()],translate=False).cmd='fxadd:'+e.key

class PM_MT_text_add(bpy.types.Menu):
    bl_idname='PM_MT_text_add'
    bl_label=''
    def draw(self,ctx):
        layout=self.layout
        for kind,(zh,en,_) in T.SELECTORS.items():
            layout.operator('pm.command',text=(zh,en)[english()],translate=False).cmd='fx:'+json.dumps(['text','add_'+kind,*target])
        layout.separator()
        fill(layout,MENU,'add',*target)

def branch(x,op):
    class Sub(bpy.types.Menu):
        bl_idname='PM_MT_text_'+x[1].lower()+('' if op=='animate' else '_add')
        bl_label=''
        def draw(self,ctx):fill(self.layout,x[2],op,*target)
    Sub.__name__=Sub.bl_idname
    return Sub

class Small:
    bl_label=''
    bl_space_type='DOPESHEET_EDITOR'
    bl_region_type='WINDOW'
    bl_options={'INSTANCED'}
    bl_ui_units_x=16

class PM_PT_text_words(Small,bpy.types.Panel):
    bl_idname='PM_PT_text_words'
    def draw(self,ctx):
        ob=chosen(ctx)
        if not ob:return
        self.layout.activate_init=True
        self.layout.textbox(ob.data,'body',text='',initial_visible_lines=3)

class PM_PT_text_code(Small,bpy.types.Panel):
    bl_idname='PM_PT_text_code'
    bl_ui_units_x=22
    def draw(self,ctx):
        from . import text_expr
        layout=self.layout
        layout.activate_init=True
        layout.textbox(ctx.window_manager,'pm_text_code',text='',initial_visible_lines=6)
        trouble=text_expr.problem(ctx.window_manager.pm_text_code or text_expr.DEFAULT)
        if trouble:layout.label(text=trouble,translate=False,icon='ERROR')
        else:layout.label(text='textIndex  textTotal  selectorValue  time',translate=False)

class PM_PT_text_name(Small,bpy.types.Panel):
    bl_idname='PM_PT_text_name'
    bl_ui_units_x=10
    def draw(self,ctx):
        self.layout.activate_init=True
        self.layout.prop(ctx.window_manager,'pm_text_name',text='')

def _code(wm,ctx):
    if quiet:return
    ob=chosen(ctx)
    try:
        T.set_code(ob,ident_of(target[1]),wm.pm_text_code)
        bpy.ops.ed.undo_push(message='PotatoKey · '+language.native('修改表达式'))
    except (ValueError,AttributeError,TypeError):pass
    redraw()

def _name(wm,ctx):
    if quiet:return
    try:
        T.rename(chosen(ctx),ident_of(target[1]),wm.pm_text_name)
        bpy.ops.ed.undo_push(message='PotatoKey · '+language.native('重命名'))
    except (ValueError,AttributeError,TypeError):pass
    redraw()

def redraw():
    from . import runner
    if runner:runner.area.tag_redraw()

CLASSES=(PM_MT_text_animate,PM_MT_text_presets,PM_MT_text_add,*(branch(x,op) for x in MENU if isinstance(x,tuple) for op in ('animate','add')),
         PM_PT_text_words,PM_PT_text_code,PM_PT_text_name)

def register():
    for cls in CLASSES:bpy.utils.register_class(cls)
    bpy.types.WindowManager.pm_text_code=bpy.props.StringProperty(update=_code,options={'SKIP_SAVE'})
    bpy.types.WindowManager.pm_text_name=bpy.props.StringProperty(update=_name,options={'SKIP_SAVE'})
    T.register()

def unregister():
    T.unregister()
    del bpy.types.WindowManager.pm_text_code,bpy.types.WindowManager.pm_text_name
    for cls in reversed(CLASSES):bpy.utils.unregister_class(cls)
