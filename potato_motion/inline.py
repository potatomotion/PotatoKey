"""Timeline expression text buffer. Drafts never write a driver before commit."""
import bpy, blf, json, re
from . import expressions as fx

class Editor:
    def __init__(self,token,label,text):
        self.token=tuple(token)
        self.label=label
        self.original=self.text=text
        self.anchor=0
        self.pos=len(text)
        self.focus=self.reveal=True
        self.muted=False
        self.graph=False
        self.preview_key=None
        self.preview=[]
        self.suggestions=[]
        self.suggest_index=0
        self.prefix=0
        self.menu_down=False
        self.drag=False
        self.error=''
        self.undo=[]
        self.redo=[]
        self.locations={}
        self.first=0

    def matches(self,t):
        return t and t[:2]==self.token[:2] and t[2] in (-1,self.token[2])

    def insert(self,rows,axes,count):
        name,path,i=self.token
        if i<0 and (name,path) in axes:return
        for j,(ob,k,c) in enumerate(rows):
            if ob.name!=name or k in (-1,-4,-5,-6,-7,-8) or k<-9:continue
            if c[0] is None:
                if (c[1].data_path,c[1].array_index)!=(path,i):continue
            elif c[0]!=path or k!=-2 and c[2]!=i:continue
            n=max(1,min(max(2,self.text.count('\n')+2+(4 if self.graph else 0)),6,count-1))
            rows[j+1:j+1]=[(ob,-8,h) for h in range(n)]
            return j,n

    def replace(self,s):
        a,b=sorted((self.anchor,self.pos))
        if len(self.text)+len(s)-b+a>1800:
            self.error='最多 1800 字符'
            return
        self.undo.append((self.text,self.pos,self.anchor))
        self.undo=self.undo[-80:]
        self.redo.clear()
        self.text=self.text[:a]+s+self.text[b:]
        self.pos=self.anchor=a+len(s)
        self.error=''
        self.focus=True

    def apply(self,view,ctx):
        self.drag=False
        self.suggestions=[]
        self.preview_key=None
        if self.original!=self.text:
            try:
                if not self.text.strip():
                    if any(fx.driver(*dst) for dst in fx.endpoint(ctx.scene,self.token)):
                        if 'FINISHED' not in bpy.ops.pm.expression('EXEC_DEFAULT',token=json.dumps(self.token),clear=True):
                            raise ValueError('未能移除表达式')
                        bpy.ops.ed.undo_push(message='PotatoKey · 移除表达式')
                    view.folded_expr.discard(self.token)
                    view.editors.pop(self.token,None)
                    view.editor=None
                    return True
                fx.prepare(ctx.scene,self.token,self.text)
                result=bpy.ops.pm.expression('EXEC_DEFAULT',token=json.dumps(self.token),formula=self.text)
                if 'FINISHED' not in result:raise ValueError('未应用，请检查公式')
                bpy.ops.ed.undo_push(message='PotatoKey · 表达式')
            except Exception as exc:
                self.error=str(exc)
                self.focus=True
                return False
            self.original=self.text
        self.error=''
        self.focus=False
        return True

    def nearest(self,x,y):
        if not self.locations:return self.pos
        points=min(self.locations.items(),key=lambda p:abs(y-p[0]))[1]
        return min(points,key=lambda p:abs(p[0]-x))[1]

    def event(self,view,ctx,e,x,y):
        k=e.type
        press=e.value in ('PRESS','DOUBLE_CLICK')
        hit=view.pick_at(x,y)
        op=hit[0] if hit else ''
        ctrl=e.ctrl or e.oskey
        if k=='WINDOW_DEACTIVATE':
            self.menu_down=self.drag=self.focus=False
            return False
        if self.suggestions and press:
            if k in ('UP_ARROW','DOWN_ARROW'):
                self.suggest_index=(self.suggest_index+(1 if k=='DOWN_ARROW' else -1))%len(self.suggestions)
                return True
            if k=='TAB' or k=='LEFTMOUSE' and op=='code_suggestion':
                self.anchor=self.prefix
                self.replace(self.suggestions[hit[1] if k=='LEFTMOUSE' else self.suggest_index])
                self.suggestions=[]
                return True
            self.suggestions=[]
            if k=='ESC':return True
        if self.menu_down and k=='LEFTMOUSE' and e.value=='RELEASE':
            self.menu_down=False
            if op=='code_menu':
                open_library(view,ctx,self)
            return True
        if self.drag and k in ('LEFTMOUSE','MOUSEMOVE'):
            if k=='LEFTMOUSE':self.drag=False
            else:self.pos=self.nearest(x,y)
            return True
        if k in ('LEFTMOUSE','RIGHTMOUSE','MIDDLEMOUSE'):
            if op.startswith('code_'):
                if k!='LEFTMOUSE' or not press:return True
                if op=='code_text':
                    if not self.focus:
                        self.focus=True
                        self.anchor,self.pos=0,len(self.text)
                        return True
                    self.pos=self.nearest(x,y)
                    if not e.shift:self.anchor=self.pos
                    if e.value=='DOUBLE_CLICK':self.anchor,self.pos=0,len(self.text)
                    else:self.drag=True
                elif op=='code_whip':
                    view.drag=('code_drag',*self.token),x,y
                    self.focus=False
                elif op=='code_graph':
                    if self.apply(view,ctx) and view.editor is self:
                        self.graph=not self.graph
                        self.reveal=True
                elif op=='code_toggle':
                    if not self.apply(view,ctx) or view.editor is not self:return True
                    try:
                        outputs=fx.endpoint(ctx.scene,self.token,True)
                        if not any(fx.driver(*d) for d in outputs):
                            self.original=''
                            if not self.apply(view,ctx):return True
                        self.muted=fx.toggle_enabled(ctx,self.token)
                    except Exception as ex:self.error=str(ex)
                elif op=='code_apply':self.apply(view,ctx)
                elif op=='code_menu':self.menu_down=True
                return True
            if press and self.focus:
                if not self.apply(view,ctx):self.focus=False
                if not (0<=x<view.width and 0<=y<view.H):return False
                if not hit:return False
            return False
        if k in ('WHEELUPMOUSE','WHEELDOWNMOUSE') and self.focus and op=='code_text':
            if press:
                self.pos=0 if k=='WHEELUPMOUSE' else len(self.text)
                self.anchor=self.pos
            return True
        if not self.focus or k in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE','WHEELUPMOUSE','WHEELDOWNMOUSE'):return False
        if not press:return True
        s=self.text
        a,b=sorted((self.anchor,self.pos))
        if k=='ESC':
            if self.text==self.original:
                view.editors.pop(self.token,None)
                view.editor=None
            else:
                self.text=self.original
                self.anchor=self.pos=len(self.text)
                self.error=''
                self.focus=False
        elif k in ('RET','NUMPAD_ENTER'):
            if e.shift:self.replace('\n')
            else:self.apply(view,ctx)
        elif ctrl and k=='A':self.anchor,self.pos=0,len(s)
        elif ctrl and k in ('C','X'):
            if a<b:
                ctx.window_manager.clipboard=s[a:b]
                if k=='X':self.replace('')
        elif ctrl and k=='V':self.replace(ctx.window_manager.clipboard.replace('\r','').replace('\t','    '))
        elif ctrl and k in ('Z','Y'):
            src,dst=(self.redo,self.undo) if k=='Y' or e.shift else (self.undo,self.redo)
            if src:
                dst.append((s,self.pos,self.anchor))
                self.text,self.pos,self.anchor=src.pop()
                self.error=''
        elif k in ('BACK_SPACE','DEL'):
            if a==b:self.anchor=max(0,a-1) if k=='BACK_SPACE' else min(b+1,len(s))
            self.replace('')
        elif k in ('HOME','END','LEFT_ARROW','RIGHT_ARROW','UP_ARROW','DOWN_ARROW'):
            p=self.pos
            start=s.rfind('\n',0,p)+1
            end=(s+'\n').find('\n',p)
            if k=='HOME':p=0 if ctrl else start
            elif k=='END':p=len(s) if ctrl else end
            elif k=='UP_ARROW':p=min(start-1,s.rfind('\n',0,max(0,start-1))+1+p-start)
            elif k=='DOWN_ARROW':p=min((s+'\n\n').find('\n',end+1),end+1+p-start)
            elif k=='LEFT_ARROW':p=a if a!=b and not e.shift else p-1
            else:p=b if a!=b and not e.shift else p+1
            self.pos=max(0,min(len(s),p))
            if not e.shift:self.anchor=self.pos
        elif not ctrl and e.unicode and e.unicode.isprintable():
            self.replace(e.unicode)
            match=re.search(r'[a-zA-Z][a-zA-Z0-9_.]{1,}$',self.text[:self.pos])
            if match:
                word=match[0].lower()
                self.prefix=match.start()
                self.suggest_index=0
                options=['transform.position','transform.scale','transform.rotation','transform.opacity','value','time','index','wiggle(2, 0.5)','random(0, 1)','linear(time, 0, 1, 0, 100)','ease(time, 0, 1, 0, 100)','Math.sin(time)','Math.cos(time)','thisComp.width','thisComp.height','thisComp.frameRate']
                if min((len(c.keyframe_points) for c in fx.animated(ctx.scene.objects[self.token[0]]) if c.data_path==self.token[1]),default=0)>=2:
                    options+=['loopOut("cycle")','loopOut("pingpong")','valueAtTime(time - 0.5)']
                for v in options:
                    if word not in v.lower() or word==v.lower():continue
                    try:fx.prepare(ctx.scene,self.token,v)
                    except Exception:continue
                    self.suggestions.append(v)
                    if len(self.suggestions)==4:break
        self.reveal=True
        return True

    def draw(self,L,R,top,bottom,rh,unit,font,box,txt,line,hit,centered,start,dot,ctx,view):
        if self.graph and top-bottom>=rh*2:
            end=bottom+min(4*rh,(top-bottom)*.66)
            result_lines(self,view,ctx,L+1,R-2,bottom+1,end,box,txt,line)
            hit(L,bottom,R-L,end-bottom,'code_chart',self.token)
            bottom=end
        height=top-bottom
        cy=top-rh*.5
        box(0,bottom,L,height,'row')
        box(L+1,bottom,R-L-1,height,'rail')
        box(L+4,bottom+2,30,height-4,'code_gutter')
        box(L+37,bottom+2,R-L-40,height-4,'code_bg')
        try:
            drivers=[fx.driver(*d) for d in fx.endpoint(ctx.scene,self.token)]
            self.muted=any(c and c.mute for c in drivers)
        except Exception:self.muted=False
        left=min(75,L*.19)
        start=min(L-82,max(start,left+88))
        txt(left,cy-4,'表达式 · '+self.label,'layer_text',12,max(15,start-left-12))
        for j,op in enumerate(('toggle','graph','whip','menu')):
            x=start+j*19
            hit(x-9,cy-rh/2,18,rh,'code_'+op,self.token)
            hot=view.pick_at(*view.mouse)==('code_'+op,self.token) if hasattr(view,'mouse') else False
            if hot and not view.popup and not self.error and not view.drag:
                hint=('启用表达式' if self.muted else '停用表达式','隐藏结果曲线' if self.graph else '显示结果曲线','拖到属性或图层','插入表达式')[j]
                txt(start-6,cy-rh-4,hint,'label',11,L-start)
            if hot or j==1 and self.graph:box(x-8,cy-8,16,16,'focus')
            col='menu_active' if hot else 'highlight' if j==1 and self.graph else 'muted'
            if not j:
                for dy in (-2,2):line([(x-4,cy+dy),(x+4,cy+dy)],col if self.muted else 'value_ink',2)
            elif j==1:
                line([(x-5,cy+5),(x-5,cy-5),(x+6,cy-5)],col,1.1)
                line([(x-4,cy-1),(x-1,cy+2),(x+2,cy-2),(x+5,cy+4)],col,1.2)
            elif j==2:
                dot(x,cy,1.3,col)
                line([(x+u,cy+v) for u,v in fx.SPIRAL],col,1.2)
            else:
                dot(x,cy,6,col)
                for dx in range(5):line([(x-1.5+dx,cy-3+dx*.7),(x-1.5+dx,cy+3-dx*.7)],'row',1.3)
        if self.error:
            dot(start-15,cy,3,'gold')
            txt(9,bottom+4,self.error[:65],'warning',12,L-15)
        hit(L+1,bottom,R-L-1,height,'code_text',self.token)
        lines=self.text.split('\n')
        row=self.text[:self.pos].count('\n')
        capacity=max(1,int(height/rh))
        self.first=max(0,min(self.first,row,len(lines)-capacity))
        if row>=self.first+capacity:self.first=row-capacity+1
        self.locations={}
        self.caret=None
        lo,hi=sorted((self.anchor,self.pos))
        offset=0
        for j,text in enumerate(lines):
            base=offset
            offset+=len(text)+1
            if not self.first<=j<self.first+capacity:continue
            y=cy-(j-self.first)*rh
            centered(L+19,y,str(j+1),'code_line',12)
            blf.size(font,round(11*unit))
            widths=[0]
            for ch in text:widths.append(widths[-1]+blf.dimensions(font,ch)[0]/unit)
            start=L+46
            shift=max(0,widths[self.pos-base]-(R-start-12)) if self.focus and j==row else 0
            pts=[(start+w-shift,base+i) for i,w in enumerate(widths) if start<=start+w-shift<=R-4]
            if not pts:continue
            self.locations[y]=pts
            a,b=pts[0][1]-base,pts[-1][1]-base
            x=lambda i:start+widths[i]-shift
            if self.focus and max(lo-base,a)<min(hi-base,b):
                box(x(max(lo-base,a)),y-rh*.41,x(min(hi-base,b))-x(max(lo-base,a)),rh*.82,'code_selected')
            for m in re.finditer(r'[A-Za-z_]\w*|\d+\.?\d*|"[^"]*"|.',text[a:b]):
                v=m[0]
                col='code_num' if v[0].isdigit() else 'code_string' if v.startswith('"') else 'code_ink' if v.isidentifier() else 'code_symbol'
                txt(x(a+m.start()),y-4.5,v,col,14,literal=True)
            if self.error and j==row:
                dot(L+31,y,2.4,'warning')
                line([(start,y-rh*.4),(max(start+4,x(b)),y-rh*.4)],'warning',1)
            if self.focus and j==row:self.caret=(x(self.pos-base),y)
            if self.focus and j==row:box(x(self.pos-base),y-rh*.4,1,rh*.8,'code_cursor')


# Entries are inserted at the selection, never evaluated by the menu.
CATEGORIES={
'Global':['time','value','index','framesToTime(1)','timeToFrames(time)','posterizeTime(12); time'],
'Vector Math':['[0, 0, 0]','value + [0, 0, 1]','length([3, 4, 0])','normalize([1, 2, 3])','dot([1,0,0], [0,1,0])','cross([1,0,0], [0,1,0])','lookAt([0,0,0], [1,1,1])'],
'Random Numbers':['wiggle(2, 0.5)','random(0, 1)','seedRandom(1, true); random(0, 1)'],
'Interpolation':['linear(time, 0, 1, 0, 100)','ease(time, 0, 1, 0, 100)','easeIn(time, 0, 1, 0, 100)','easeOut(time, 0, 1, 0, 100)'],
'Color Conversion':['rgbToHsl([1, 0, 0])','hslToRgb([0.5, 1, 0.5])','hexToRgb("FF8800")'],
'Other Math':['clamp(value, 0, 100)','degreesToRadians(90)','radiansToDegrees(Math.PI)'],
'JavaScript Math':['Math.PI','Math.sin(time)','Math.cos(time)','Math.tan(time)','Math.abs(value)','Math.sqrt(4)','Math.pow(value, 2)','Math.round(value)','Math.floor(value)','Math.ceil(value)','Math.min(value, 10)','Math.max(value, 0)','Math.exp(-time)'],
'Comp':['thisComp.width','thisComp.height','thisComp.frameRate','thisComp.frameDuration','thisComp.duration','thisComp.numLayers'],
'Dropdown Menu':['round(effect("滑块"))','round(effect("滑块")) == 1 ? 100 : 0'],
'Footage':[], 'Layer':['transform.position','transform.rotation','transform.scale','transform.opacity'],
'Camera':[], 'Light':[], 'Effect':['effect("滑块")','effect("滑块")("Slider")'],
'Path Property':[], 'Property':['value','velocity','speed','numKeys','valueAtTime(time - 0.5)','velocityAtTime(time)','speedAtTime(time)','loopIn("cycle")','loopOut("cycle")','loopOut("pingpong")','loopOut("offset")'],
'Key':['key(1).time','key(1).value','key(numKeys).time','key(numKeys).value'],
'Marker Key':[], 'Project':['project.numItems','project.bitsPerChannel'], 'Text':[]}

# Chinese display text for the library. Group keys and inserted code stay as they are.
GROUP_ZH={'Global':'全局','Vector Math':'向量运算','Random Numbers':'随机数','Interpolation':'插值',
 'Other Math':'其他运算','JavaScript Math':'数学函数','Comp':'合成','Layer':'图层','Effect':'效果','Property':'属性','Key':'关键帧'}
PROP_ZH={'position':'位置','rotation':'旋转','scale':'缩放'}
NOTES=dict(line.split('|',1) for line in """
time|当前时间（秒）
index|图层序号
framesToTime(1)|帧数转秒
timeToFrames(time)|秒转帧数
posterizeTime(12); time|按 12 帧/秒抽帧
[0, 0, 0]|三维数值
value + [0, 0, 1]|Z 轴加 1
length([3, 4, 0])|向量长度
normalize([1, 2, 3])|单位向量
dot([1,0,0], [0,1,0])|点积
cross([1,0,0], [0,1,0])|叉积
lookAt([0,0,0], [1,1,1])|朝向目标点
wiggle(2, 0.5)|每秒 2 次，幅度 0.5
random(0, 1)|0 到 1 随机
seedRandom(1, true); random(0, 1)|固定随机值
linear(time, 0, 1, 0, 100)|线性映射
ease(time, 0, 1, 0, 100)|缓入缓出映射
easeIn(time, 0, 1, 0, 100)|缓入映射
easeOut(time, 0, 1, 0, 100)|缓出映射
clamp(value, 0, 100)|限制在范围内
degreesToRadians(90)|角度转弧度
radiansToDegrees(Math.PI)|弧度转角度
Math.PI|圆周率
Math.sin(time)|正弦
Math.cos(time)|余弦
Math.tan(time)|正切
Math.abs(value)|绝对值
Math.sqrt(4)|平方根
Math.pow(value, 2)|乘方
Math.round(value)|四舍五入
Math.floor(value)|向下取整
Math.ceil(value)|向上取整
Math.min(value, 10)|取较小值
Math.max(value, 0)|取较大值
Math.exp(-time)|指数衰减
thisComp.width|合成宽度
thisComp.height|合成高度
thisComp.frameRate|帧率
thisComp.frameDuration|每帧时长（秒）
thisComp.duration|合成时长（秒）
thisComp.numLayers|图层数量
value|当前属性值
velocity|变化速度
speed|速度大小
numKeys|关键帧数量
valueAtTime(time - 0.5)|0.5 秒前的值
velocityAtTime(time)|指定时间的变化速度
speedAtTime(time)|指定时间的速度大小
loopIn("cycle")|向前循环
loopOut("cycle")|向后循环
loopOut("pingpong")|往返循环
loopOut("offset")|递增循环
key(1).time|首个关键帧时间
key(1).value|首个关键帧数值
key(numKeys).time|末个关键帧时间
key(numKeys).value|末个关键帧数值
""".strip().splitlines())

def snippet_label(group,name,value):
    from . import language
    code=language.current(bpy.context)
    if code=='ZH':
        if name==value and value in NOTES:return name+'    '+NOTES[value]
        owner,mark,prop=name.rpartition(' · ')
        if group=='Layer' and mark and prop in PROP_ZH:return owner+mark+PROP_ZH[prop]
    elif code=='EN' and group=='Property':return language.english(name)
    return name

def group_label(group):
    from . import language
    return GROUP_ZH.get(group,group) if language.current(bpy.context)=='ZH' else group

def entries(group,ctx):
    for src in CATEGORIES[group]:yield src,src
    s=ctx.scene
    if group=='Footage':
        for im in bpy.data.images:
            if im.size[0]:
                for axis,v in zip(('width','height'),im.size):yield im.name+' · '+axis+'  (当前值)',str(v)
    if group=='Marker Key':
        for m in s.timeline_markers:yield m.name+' · time',f'framesToTime({m.frame})'
    if group=='Path Property':
        for ob in s.objects:
            if ob.type=='CURVE':
                for i,sp in enumerate(ob.data.splines):
                    yield ob.name+' · '+str(i+1)+'  长度 (当前值)',str(round(sp.calc_length(),6))
    if group=='Text':
        for ob in s.objects:
            if ob.type=='FONT':yield ob.name+' · 字符数 (当前值)',str(len(ob.data.body))
    if group in ('Camera','Light','Layer'):
        for ob in s.objects:
            if group!='Layer' and ob.type!=group.upper():continue
            name=json.dumps(ob.name,ensure_ascii=False)
            for p in ('position','rotation','scale'):
                yield ob.name+' · '+p,f'thisComp.layer({name}).{p}'
            if group=='Camera':yield ob.name+' · 焦距 (当前值)',str(ob.data.lens)
            if group=='Light':yield ob.name+' · 功率 (当前值)',str(ob.data.energy)

def category(group,i):
    def draw(menu,ctx):
        found=False
        for name,value in entries(group,ctx):
            found=True
            menu.layout.operator('pm.command',text=name,translate=False).cmd='snippet:'+value
        if not found:menu.layout.label(text='当前场景没有对应数据')
        if group=='Property':
            menu.layout.separator()
            for n,(_,title,_) in enumerate(fx.PRESETS[1:],1):
                menu.layout.operator('pm.command',text=title).cmd='preset:'+str(n)
    return type('PM_MT_category_'+str(i),(bpy.types.Menu,),dict(bl_label=group,draw=draw,__module__=__name__))

MENUS=tuple(category(group,i) for i,group in enumerate(CATEGORIES))
def library(menu,ctx):
    for cls in MENUS:menu.layout.menu(cls.__name__,text=cls.bl_label,translate=False)


# Collect the add-on's existing layout callbacks without touching the user's theme.
from types import SimpleNamespace

class MenuRows:
    def __init__(self,items=None):
        self.layout=self
        self.items=[] if items is None else items
        self.enabled=True
        self.pair=False
    def column(self,**kw):return MenuRows(self.items)
    def split(self,**kw):
        row=self.column()
        row.pair=True
        return row
    def item(self,text,kind,icon=''):
        args=SimpleNamespace()
        self.items.append((text,kind if self.enabled else 'disabled',icon,args))
        return args
    def separator(self):self.item('','separator')
    def label(self,text,**kw):
        if self.pair and self.items and self.items[-1][1]=='pair':
            a,_,i,props=self.items[-1]
            self.items[-1]=(a+'     '+text,'help',i,props)
        else:self.item(text,'pair' if self.pair else 'heading')
    def operator(self,idname,text,icon='',**kw):return self.item(text,idname,icon)
    def menu(self,idname,text,**kw):self.item(text,'branch').idname=idname
    def submenu(self,text):
        child=MenuRows()
        self.item(text,'branch').children=child.items
        return child

def menu_surface(stamp,x,y,w,h,unit):
    stamp(x+w/2,y+h/2,w,h,3,'menu_bg',1/unit,'menu_edge')

class Popup:
    def __init__(self,draw,ctx,title=''):
        root=MenuRows()
        if title:root.label(title)
        draw(root,ctx)
        self.cascade=any(hasattr(args,'children') for _,_,_,args in root.items)
        self.rows=[root.items,[]]
        self.index=[-1,-1]
        self.scroll=[0,0]
        self.level=0
        self.capacity=[1,1]
        self.branch=-1

    def choose(self,ctx,depth,i):
        self.level=depth
        self.index[depth]=i
        if not depth and self.branch!=i:
            self.branch=i
            self.rows[1]=[]
            self.scroll[1]=0
            self.index[1]=-1
            if i>=0 and self.rows[0][i][1]=='branch':
                args=self.rows[0][i][3]
                if hasattr(args,'children'):
                    self.rows[1]=args.children
                    return
                child=MenuRows()
                for name,value in self.groups[args.idname]:
                    child.operator('pm.command',text=snippet_label(args.idname,name,value)).cmd='snippet:'+value
                self.rows[1]=child.items

    def paint(self,view,x,y,W,H,unit,font,stamp,txt,line,dot):
        def panel(depth,x,y):
            items=self.rows[depth]
            if not items:return
            # Translate before measuring. Never translate a scene name or code.
            from . import language
            if language.current(bpy.context)=='EN':
                items=[(text if getattr(args,'cmd','').startswith(('comp:jump:','comp:switch:','comp:insert:','snippet:','fxset:'))
                        else language.english(text),kind,icon,args) for text,kind,icon,args in items]
            blf.size(font,round(11*unit))
            pad=31
            w=min(W-10,max(212 if self.cascade else 184,min(490,2*pad+8+max(blf.dimensions(font,r[0][:80])[0]/unit for r in items))))
            if self.cascade:
                # Keep the root stationary while opening children of different widths.
                if depth:
                    w=min(w,max(left-4,W-left-root_width-4))
                else:
                    w=min(w,(W-10)*.48)
                    reserve=min(W-10-w,490 if any(r[1]=='help' for *_,a in items for r in getattr(a,'children',())) else 310)
                    if x+w+reserve>W-5 and x<reserve+5:
                        x=W-5-w-reserve if x<W/2-w/2 else reserve+5
            if depth and x+w>W-5:x=left-w+1
            x=max(5,min(x,W-5-w))
            rules=sum(k=='separator' for _,k,_,_ in items)
            room=H-18-rules*7
            step=20
            if not depth and self.cascade and len(items)<=12:
                step=min(step,max(16,int(room/max(1,len(items)-rules))))
            n=len(items) if step*(len(items)-rules)<=room else max(1,int((H-18)/step))
            self.capacity[depth]=n
            first=self.scroll[depth]=min(max(0,self.scroll[depth]),len(items)-n)
            visible=items[first:first+n]
            h=8+sum(7 if k=='separator' else step for _,k,_,_ in visible)
            top=max(h+5,min(H-5,y))
            cy=top-4
            menu_surface(stamp,x,top-h,w,h,unit)
            child_y=top
            for i,(text,kind,icon,args) in enumerate(visible,first):
                if kind=='separator':
                    stamp(x+w/2,cy-3.5,w-14,1/unit,0,'menu_rule')
                    cy-=7
                    continue
                enabled=kind not in ('heading','disabled','help','pair')
                lit=enabled and self.index[depth]==i
                if lit:
                    child_y=cy+4
                    stamp(x+w/2,cy-step/2,w-7,step-1,2.5,'menu_hover')
                col='menu_active' if lit else 'menu_dim' if kind=='disabled' else 'menu_muted' if kind=='heading' else 'menu_text'
                mid=cy-step/2
                if icon in ('CHECKBOX_HLT','CHECKMARK'):
                    line([(x+9,mid),(x+13,mid-3),(x+19,mid+4)],col,1.7)
                elif icon=='CHECKBOX_DEHLT':
                    stamp(x+14,mid,10,10,2,'menu_hover' if lit else 'menu_bg',1/unit,'menu_muted')
                if kind=='disabled' and self.index[depth]==i and hasattr(args,'reason'):
                    text=language.english(args.reason) if language.current(bpy.context)=='EN' else args.reason
                    col='menu_text'
                    stamp(x+w/2,mid,w-8,step-2,2,'menu_rule')
                if kind=='branch':stamp(x+w-11,mid,6,6,0,'menu_muted',kind=(-3,0))
                if kind in ('pm.command','disabled') and '    ' in text:
                    label,shortcut=text.split('    ',1)
                    shortcut=shortcut.strip()
                    blf.size(font,round(11*unit))
                    sx=x+w-10-blf.dimensions(font,shortcut)[0]/unit
                    txt(x+pad,mid-4,label,col,13,sx-x-pad-6)
                    txt(sx,mid-4,shortcut,'menu_dim' if kind=='disabled' else 'menu_muted',13)
                else:
                    inset=9 if kind=='heading' else pad
                    txt(x+inset,mid-4,text[:90],col,13,w-inset-(23 if kind=='branch' else 10),literal=True)
                view.pop_hits.append((x,cy-step,w,step,(depth,i)))
                cy-=step
            if len(items)>n:
                size=(h-10)*n/len(items)
                stamp(x+w-3,top-5-size/2-(h-10-size)*first/(len(items)-n),2,size,1,'menu_muted')
            return x,w,child_y
        left,root_width,anchor=panel(0,x-10,y+5)
        if self.rows[1]:panel(1,left+root_width-1,anchor)

    def event(self,view,ctx,e,x,y):
        k=e.type
        hit=next((v for a,b,w,h,v in reversed(view.pop_hits) if a<=x<a+w and b<=y<b+h),None)
        if k=='WINDOW_DEACTIVATE' or k in ('RIGHTMOUSE','ESC') and e.value=='PRESS':
            view.popup=None
            return
        if k.startswith('WHEEL'):
            d=hit[0] if hit else self.level
            self.scroll[d]+= -2 if k=='WHEELUPMOUSE' else 2
            self.choose(ctx,d,-1)
            return
        if k=='MOUSEMOVE':
            if hit:self.choose(ctx,*hit)
            elif self.index[self.level]>=0 and self.rows[self.level][self.index[self.level]][1]=='disabled':self.index[self.level]=-1
            return
        if e.value!='PRESS':return
        d=self.level
        if k=='LEFT_ARROW':
            self.level=0
            return
        if k in ('DOWN_ARROW','UP_ARROW','RIGHT_ARROW'):
            if k=='RIGHT_ARROW':
                if not self.rows[1]:return
                d=1
            step=-1 if k=='UP_ARROW' else 1
            rows=self.rows[d]
            for j in range(1,len(rows)+1):
                i=(self.index[d]+j*step)%len(rows)
                if rows[i][1] not in ('separator','heading','help','disabled'):
                    self.choose(ctx,d,i)
                    self.scroll[d]=max(i-self.capacity[d]+1,min(i,self.scroll[d]))
                    break
            return
        if k=='LEFTMOUSE':
            if not hit:
                view.popup=None
                return
            self.choose(ctx,*hit)
        elif k not in ('RET','NUMPAD_ENTER'):return
        d=self.level
        i=self.index[d]
        if i<0:return
        _,kind,_,args=self.rows[d][i]
        if kind=='branch':
            self.level=1
            return
        if not kind.startswith('pm.'):return
        view.popup=None
        if kind=='pm.command':view.command(ctx,args.cmd)
        elif kind=='pm.expression':
            if 'FINISHED' in bpy.ops.pm.expression('INVOKE_DEFAULT',**vars(args)):
                token=tuple(json.loads(args.token))
                for key,ed in list(view.editors.items()):
                    if ed.matches(token):
                        del view.editors[key]
                        if view.editor is ed:view.editor=None
                bpy.ops.ed.undo_push(message='PotatoKey · 更新表达式' if getattr(args,'upgrade',False) else 'PotatoKey · 移除表达式')
        elif kind=='pm.add_effect':
            if 'FINISHED' in bpy.ops.pm.add_effect(**vars(args)):bpy.ops.ed.undo_push(message='PotatoKey · 添加效果')


# Evaluate only arithmetic produced by the driver compiler. Never execute text from a blend.
import ast, math, operator
from functools import lru_cache
OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,
     ast.Gt:operator.gt,ast.Lt:operator.lt,ast.GtE:operator.ge,ast.LtE:operator.le,ast.Eq:operator.eq,ast.NotEq:operator.ne}
FUN={n:getattr(math,n) for n in 'sin cos tan asin acos atan atan2 sqrt log exp floor ceil trunc radians degrees fmod pow'.split()}
def smooth(a,b,t):
    x=min(1,max(0,(t-a)/(b-a)))
    return x*x*(3-2*x)
FUN.update(abs=abs,round=round,min=min,max=max,clamp=lambda x,a,b:min(b,max(x,a)),lerp=lambda a,b,t:a+(b-a)*t,smoothstep=smooth)
@lru_cache(maxsize=256)
def evaluator(source):
    def walk(n):
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):return lambda env:float(n.value)
        if isinstance(n,ast.Name):return lambda env:env[n.id]
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.UAdd,ast.USub)):
            f=walk(n.operand)
            return (lambda env:-f(env)) if isinstance(n.op,ast.USub) else f
        if isinstance(n,(ast.BinOp,ast.Compare)):
            a=walk(n.left)
            if isinstance(n,ast.Compare):op,b=OPS[type(n.ops[0])],walk(n.comparators[0])
            else:op,b=OPS[type(n.op)],walk(n.right)
            return lambda env:op(a(env),b(env))
        if isinstance(n,ast.IfExp):
            test,a,b=map(walk,(n.test,n.body,n.orelse))
            return lambda env:a(env) if test(env) else b(env)
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name):
            fn=FUN[n.func.id]
            args=list(map(walk,n.args))
            return lambda env:fn(*(f(env) for f in args))
        raise ValueError('不支持此驱动的预览')
    return walk(ast.parse(source,mode='eval').body)

def resolver(dst,seen,raw_input=False):
    if dst in seen or len(seen)>12:raise ValueError('引用过深')
    owner,path,i=dst
    c=fx.raw_driver(*dst) if raw_input else fx.driver(*dst)
    base=next((f for f in fx.curves(owner) if f.data_path==path and f.array_index==i and not f.mute),None)
    if not c or c.mute:
        if base:return base.evaluate
        v=fx.read(*dst)
        return lambda frame:v
    if not fx.tag(c):raise ValueError('无法预览外部驱动')
    variables={}
    samples=[]
    for var in c.driver.variables:
        if var.name.startswith('pmx_'):continue
        if var.name.startswith('k'):
            helper=fx.sampler(c,int(var.name[1:]))
            if not helper:raise ValueError('采样数据丢失')
            samples.append((var.name,evaluator(helper.driver.expression),helper.evaluate))
        else:
            target=var.targets[0]
            raw=target.data_path
            match=re.fullmatch(r'(.+)\[(\d+)\]',raw)
            p,j=(match[1],int(match[2])) if match else (raw,0)
            ob=target.id
            if p.startswith('node_tree.'):ob,p=ob.node_tree,p[10:]
            variables[var.name]=resolver((ob,p,j),seen|{dst},True)
    fn=evaluator(c.driver.expression)
    proxy=not raw_input and fx.metadata(c).get('proxy')
    static=fx.read(*dst)
    def value(frame):
        env={'frame':frame,'pi':math.pi}
        for name,get in variables.items():env[name]=get(frame)
        for name,clock,sample in samples:env[name]=sample(clock(env))
        result=fn(env)
        if proxy:
            raw=base.evaluate(frame) if base else static
            return raw*result if proxy=='scale' else raw+result
        return result
    return value

def result_lines(ed,view,ctx,left,right,bot,top,box,txt,line):
    box(left,bot,right-left,top-bot,'ruler')
    try:
        inputs=fx.endpoint(ctx.scene,ed.token)
        sig=(view.left,view.length,ed.original,ed.muted,tuple((fx.read(*d),bool(fx.driver(*d))) for d in inputs))
        if ed.preview_key!=sig and (not ctx.screen.is_animation_playing or ed.preview_key is None or ed.preview_key[:4]!=sig[:4]):
            series=[]
            for dst in inputs:
                get=resolver(dst,set())
                scale=fx.factor(dst[1],dst[2])
                values=[scale*get(view.left+view.length*i/160) for i in range(161)]
                if not all(map(math.isfinite,values)):raise ValueError()
                series.append(values)
            ed.preview,ed.preview_key=series,sig
        lo=min(map(min,ed.preview))
        hi=max(map(max,ed.preview))
        for j,arr in enumerate(ed.preview):
            col=('axis_x','axis_y','axis_z','axis_w')[j] if len(inputs)>1 else 'guide'
            line([(left+i*(right-left)/160,(bot+top)/2 if hi==lo else bot+5+(v-lo)*(top-bot-10)/(hi-lo)) for i,v in enumerate(arr)],col,1.5)
        txt(10,bot+6,'表达式结果   %.4g – %.4g'%(lo,hi),'layer_text',12,left-18)
        x=left+(ctx.scene.frame_current_final-view.left)/view.length*(right-left)
        if left<x<right:line([(x,bot),(x,top)],'head',1)
    except Exception:txt(left+9,bot+6,'当前区间无法采样此表达式','warning',12)

def available(ctx,ed):
    # Only offer templates that compile for this row, with its current animation.
    result={}
    outputs=fx.endpoint(ctx.scene,ed.token,True)
    keyed=[next((len(c.keyframe_points) for c in fx.curves(o) if c.data_path==p and c.array_index==a),0) for o,p,a in outputs]
    for group in ('Global','Vector Math','Random Numbers','Interpolation','Other Math','JavaScript Math','Comp','Layer','Effect','Property','Key'):
        choices=[]
        if group=='Layer':
            candidates=[]
            for ob in ctx.scene.objects:
                if ob.name==ed.token[0]:continue
                name=json.dumps(ob.name,ensure_ascii=False)
                for prop in ('position','rotation','scale'):
                    expr=f'thisComp.layer({name}).{prop}'
                    if len(outputs)==1:expr+='['+str(min(2,outputs[0][2]))+']'
                    candidates.append((ob.name+' · '+prop,expr))
        elif group=='Effect':
            candidates=[(k,'effect('+json.dumps(k,ensure_ascii=False)+')') for k,v in ctx.scene.objects[ed.token[0]].items() if isinstance(v,(int,float)) and not k.startswith(('pm','_'))]
        else:candidates=list(entries(group,ctx))
        if group=='Property':candidates+= [(name,v) for _,name,v in fx.PRESETS[1:]]
        for title,v in candidates:
            if ('loop' in v and min(keyed)<2 or ('AtTime' in v or group=='Key' or v in ('velocity','speed','numKeys')) and not min(keyed)):continue
            if v.startswith('value + [') and len(outputs)!=3:continue
            if v.startswith('[') and len(outputs)==1:continue
            if 'lookAt' in v and ed.token[1]!='rotation_euler':continue
            if title in ('上下浮动','三维环绕') and ed.token[1]!='location':continue
            if title=='持续旋转' and ed.token[1]!='rotation_euler':continue
            if title=='呼吸缩放' and ed.token[1]!='scale':continue
            if title=='闪烁' and ed.token[1]!='color':continue
            try:fx.prepare(ctx.scene,ed.token,v)
            except Exception:continue
            if not any(z[1]==v for z in choices):choices.append((title,v))
        if choices:result[group]=choices
    return result

def open_library(view,ctx,ed):
    groups=available(ctx,ed)
    def draw(menu,ctx):
        for group in groups:menu.layout.menu(group,text=group_label(group))
    view.open_menu(draw)
    if view.popup:view.popup[1].groups=groups

def ref_text(dst,target):
    name,path,axis=target
    attr={'location':'position','rotation_euler':'rotation','scale':'scale','color':'opacity'}.get(path)
    if not attr:return None
    text='thisComp.layer('+json.dumps(name,ensure_ascii=False)+').'+attr
    if axis<0 and dst[2]>=0:axis=min(2,dst[2])
    if axis>=0 and path!='color':text+=f'[{axis}]'
    return text

