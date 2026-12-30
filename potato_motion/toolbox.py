"""The sidebar of the timeline: curves, align, stagger and nulls, one tab each.

It looks and folds like the sidebar of the 3D view. The timeline gives it room instead of lying under it."""
import json
import math
import time
from types import SimpleNamespace
import blf
import bpy
from . import arrange,easings,language,native_text

STAGGER=('align','对齐起点',(0,0,0)),('down','从上往下',(0,1,2)),('up','从下往上',(2,1,0)),('random','随机',(1,2,0))
NULLS=('one','共用一个'),('each','每层各一个')
TAGS=('tag_a','tag_b','tag_c','tag_d')
WHEEL=('WHEELUPMOUSE','WHEELDOWNMOUSE')
STILL=('MOUSEMOVE','INBETWEEN_MOUSEMOVE','LEFTMOUSE','RIGHTMOUSE','MIDDLEMOUSE',*WHEEL)


def remembered(ctx):
    from . import layout_setting
    try:data=json.loads(layout_setting(ctx.preferences,'toolbox') or '{}')
    except ValueError:data={}
    return data if isinstance(data,dict) else {}

def remember(ctx,**values):
    from . import layout_setting
    layout_setting(ctx.preferences,'toolbox',json.dumps({**remembered(ctx),**values}))

def corner(kind='wcol_menu_back'):
    """The corners of a native popover or tab, in interface units. Measured: Blender draws 9 units per 1.0, not the 20 its source suggests."""
    return getattr(bpy.context.preferences.themes[0].user_interface,kind).roundness*9

def surface(ui,x,y,w,h):
    ui.stamp(x+w/2,y+h/2,w,h,corner(),'win_bg',1/ui.unit,'win_edge')

def polygon(ui,points,col):
    """A filled convex shape with a smooth outline."""
    import gpu
    from gpu_extras.batch import batch_for_shader
    from . import rgb
    shader=gpu.shader.from_builtin('UNIFORM_COLOR')
    batch=batch_for_shader(shader,'TRI_FAN',{'pos':[(px*ui.unit,py*ui.unit) for px,py in points]})
    shader.bind()
    shader.uniform_float('color',rgb(col))
    batch.draw(shader)
    ui.line([*points,points[0]],col,1)


WIDE=268          # Sidebar width in interface units, tabs included
TABS=20
SLIDE=.22         # Seconds, and the pace of Blender's sidebars: TIMEOUT and TIMESTEP in screen_ops.cc
STEP=1/60
GAP=4
HEADER=22

class Page:
    """One tab. Its panels stack from the top and fold on their own."""
    key=tab=''
    panels=()     # (name, title)
    def __init__(self,shelf,ctx):
        self.shelf=shelf
        self.drag=self.field=None
        self.hits=[]
        self.rect=0,0,0,0
        self.mouse=-1,-1
        self.scroll=self.extra=0
        self.setup(remembered(ctx))

    def setup(self,saved):pass
    def tall(self,panel,w):return 100
    def body(self,view,panel,x,y,w,h):pass

    def inside(self,x,y):
        a,b,w,h=self.rect
        return a<=x<a+w and b<=y<b+h

    @property
    def stack(self):
        """The panels in the order they were dragged to."""
        order=self.shelf.order.get(self.key,[])
        return sorted(self.panels,key=lambda p:order.index(p[0]) if p[0] in order else 99)

    # ---- drawing

    def rows(self,w):return [(name,title,0 if name in self.shelf.folded else self.tall(name,w-18)+13) for name,title in self.stack]
    def total(self,w):return sum(HEADER+GAP+h for _,_,h in self.rows(w))+6

    def paint(self,view,ui,x,w,H,mouse):
        self.ui=ui
        self.hits=[]
        self.mouse=mouse
        self.rect=x,self.shelf.floor,w,H-self.shelf.floor
        self.spots=[]
        inner=w-18
        rows=self.rows(w)
        total=self.total(w)
        self.extra=max(0,total-H)
        self.scroll=max(0,min(self.scroll,self.extra))
        top=H-6+self.scroll
        for name,title,h in rows:
            y=top-HEADER-h
            held=self.shelf.drag and self.shelf.drag[0]=='order' and self.shelf.drag[2]==name
            ui.stamp(x+w/2,y+(HEADER+h)/2,w,HEADER+h,corner(),'side_panel',1/ui.unit,'win_choice' if held else 'side_line')
            self.spots.append((name,y,top))
            lit=self.hot(x,top-HEADER,w,HEADER,'fold',name)
            ink='win_active' if lit else 'side_text'
            cx,cy=x+13,top-HEADER/2
            ui.line([(cx-2,cy+4),(cx+2,cy),(cx-2,cy-4)] if not h else [(cx-4,cy+2),(cx,cy-2),(cx+4,cy+2)],ink,1.5)
            ui.txt(x+25,cy-4.5,title,ink,13,w-52)
            over=self.hot(x+w-26,top-HEADER,24,HEADER,'grip',name)
            for i in range(4):
                for j in range(2):ui.stamp(x+w-20+i*3.6,cy-1.8+j*3.6,1.5,1.5,0,'side_text' if over or held else 'side_muted')
            if h:self.body(view,name,x+9,y+9,inner,h-13)
            top=y-GAP
        if self.extra:
            size=max(24,H*H/total)
            ui.stamp(x+w+2,H-size/2-(H-size)*self.scroll/self.extra,2.4,size,1,'side_hover')

    def measure(self,text):
        blf.size(self.ui.font,round(11*self.ui.unit))
        return blf.dimensions(self.ui.font,text)[0]/self.ui.unit

    def hot(self,x,y,w,h,*what):
        self.hits.append((x,y,w,h,what))
        mx,my=self.mouse
        return x<=mx<x+w and y<=my<y+h and not self.drag

    def button(self,x,y,w,h,label,*what,on=False):
        lit=self.hot(x,y,w,h,*what)
        self.ui.rounded(x,y,w,h,'win_choice' if on else 'side_hover' if lit else 'side_button',3)
        self.ui.centered(x+w/2,y+h/2,label,'win_active' if lit or on else 'side_text')
        return lit

    def card(self,x,y,w,h,label,*what):
        """A picture in a dark well with its name below, like a curve on the shelf."""
        lit=self.hot(x,y,w,h,*what)
        self.ui.stamp(x+w/2,y+(h+17)/2,w,h-17,3,'side_button' if lit else 'side_well',1/self.ui.unit,'side_rule')
        self.wrapped(x+w/2,y+3,label,w-2,'win_active' if lit else 'side_text')

    def wrapped(self,cx,y,text,w,col='side_muted'):
        """One centred line, cut to the room there is."""
        text=self.ui_text(text)
        size=min(w,self.measure(text))
        self.ui.txt(cx-size/2,y,text,col,12,w,literal=True)

    def ui_text(self,text):return language.native(text)

    # ---- typing

    def text_field(self,field,x,y,w,h=20):
        ui=self.ui
        ui.stamp(x+w/2,y+h/2,w,h,3,'side_well',1,'warning' if field.invalid else 'win_choice')
        text=field.search
        start=min(field.first,field.search_cursor)
        while start<field.search_cursor and self.measure(text[start:field.search_cursor])>w-14:start+=1
        while start and self.measure(text[start-1:])<=w-14:start-=1
        field.first=start
        a,b=sorted((max(start,field.search_anchor),max(start,field.search_cursor)))
        left=x+6
        base=y+h/2-4.5
        if b>a:
            p,q=self.measure(text[start:a]),min(w-12,self.measure(text[start:b]))
            ui.box(left+p,base-2.5,q-p,14,'win_choice')
        ui.txt(left,base,text[start:],'search_text',13,w-11,literal=True)
        ui.box(left+self.measure(text[start:field.search_cursor]),base-2,1,13,'search_text')
        self.hits.append((x,y,w,h,('field',)))

    def type(self,view,kind,text,**more):
        self.field=SimpleNamespace(kind=kind,search=text,search_cursor=len(text),search_anchor=0,search_selecting=False,
            area=view.area,begin_search=lambda:None,first=0,invalid=False,scroll=0,reveal=False,**more)

    def commit(self,view,ctx):
        field=self.field
        try:keep=self.accept(view,ctx,field,field.search.strip())
        except (ValueError,OverflowError):
            field.invalid=True
            return False
        except OSError as exc:view.say('曲线库无法写入：'+str(exc))
        if self.field is field:self.field=None
        return True

    def accept(self,view,ctx,field,text):pass

    # ---- input. True when the page used the event.

    def event(self,view,ctx,e,x,y):
        k=e.type
        press=e.value in ('PRESS','DOUBLE_CLICK')
        hit=next((v for i,j,w,h,v in reversed(self.hits) if i<=x<i+w and j<=y<j+h),None)
        if k=='WINDOW_DEACTIVATE':
            if self.drag:self.release(view,ctx,True)
            self.drag=self.field=None
            return False
        if self.drag:return self.dragging(view,ctx,e,x,y)
        if self.field:
            if k=='LEFTMOUSE' and press:
                if hit==('field',):return True
                if not self.commit(view,ctx):self.field=None
                if not self.inside(x,y):return False
            elif k in ('RET','NUMPAD_ENTER','TAB') and press:
                self.commit(view,ctx)
                return True
            elif k=='ESC' and press:
                self.field=None
                return True
            elif k not in STILL and not k.startswith('TIMER'):
                if press:
                    field=self.field
                    if (e.ctrl or e.oskey) and k=='A':field.search_anchor,field.search_cursor=0,len(field.search)
                    else:type(view).search_input(field,ctx,e,x,y,True)
                    field.invalid=False
                return True
        if not self.inside(x,y):return False
        if k in WHEEL:
            step=1 if k=='WHEELUPMOUSE' else -1
            if not self.wheel(ctx,step,hit):self.scroll=max(0,min(self.extra,self.scroll-step*36))
            return True
        if k in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE'):return True
        if k=='RIGHTMOUSE':
            if press and hit:self.menu(view,ctx,hit)
            return True
        if k=='LEFTMOUSE':
            if press and hit:
                if hit[0]=='fold':self.shelf.fold(ctx,hit[1])
                else:self.click(view,ctx,hit,e,x,y)
            return True
        # Everything else is still a timeline shortcut.
        return press and self.shortcut(view,ctx,k)

    def dragging(self,view,ctx,e,x,y):
        done=e.type=='LEFTMOUSE' and e.value=='RELEASE'
        if e.type in ('ESC','RIGHTMOUSE') and e.value=='PRESS':
            self.release(view,ctx,True)
            self.drag=None
            return True
        if e.type=='MOUSEMOVE' or done:self.follow(view,ctx,e,x,y)
        if done:
            self.release(view,ctx,False)
            self.drag=None
        return True

    SLIDERS=()        # Commands of numbers that can be dragged sideways
    def sliding(self):return False
    def pointer(self,x,y):
        if self.drag:return 'MOVE_X' if self.sliding() else None
        hit=next((v for i,j,w,h,v in reversed(self.hits) if i<=x<i+w and j<=y<j+h),None)
        return 'MOVE_X' if hit and hit[0] in self.SLIDERS and self.inside(x,y) else None

    def wheel(self,ctx,step,hit):return False
    def menu(self,view,ctx,hit):pass
    def click(self,view,ctx,hit,e,x,y):pass
    def follow(self,view,ctx,e,x,y):pass
    def release(self,view,ctx,cancel):pass
    def shortcut(self,view,ctx,key):return False




class Curves(Page):
    key,tab='curves','曲线'
    panels=()
    PLAIN=1/3,0,2/3,1     # Easy ease, where the panel starts and what a reset goes back to
    MODES=('value','数值'),('speed','速度')
    CELL=65
    SLIDERS='start','end'
    def sliding(self):return self.drag[0]=='slide'
    @property
    def held(self):
        """The handle being dragged in the graph."""
        return None if not self.drag or self.sliding() else self.drag[0]

    def setup(self,saved):
        self.curve=self.PLAIN
        self.picked=-1
        self.gone=None     # (position, row) of the curve deleted last
        self.span=None     # Range on show during a drag. It only grows, so the curve never leaves the plot
        self.live=[]
        self.plot=0,0,1,1
        self.show('value' if saved.get('graph')=='value' else 'speed')

    def show(self,mode):
        self.mode=mode
        self.panels=('graph','速度曲线' if mode=='speed' else '数值曲线'),('library','曲线库')

    def tall(self,panel,w):
        if panel=='graph':return round(w*.66)+49+30
        self.columns=max(2,int((w+7)/72))
        return math.ceil(len(easings.load())/self.columns)*self.CELL-3+(27 if self.gone else 0)

    def body(self,view,panel,x,y,w,h):
        if panel=='library':
            self.library(x,y,w,h)
            return
        ui=self.ui
        half=(w-1)/2
        for i,(mode,label) in enumerate(self.MODES):
            at=x+i*(half+1)
            on=mode==self.mode
            lit=self.hot(at,y+h-22,half,22,'mode',mode)
            ui.rounded(at,y+h-22,half,22,'win_choice' if on else 'side_hover' if lit else 'side_button',3)
            ink='win_active' if on or lit else 'side_text'
            name=self.ui_text(label)
            left=at+(half-self.measure(name)-21)/2
            ui.layer_icon(5 if mode=='value' else 6,left+7,y+h-11,size=16,ink=ink)
            ui.txt(left+21,y+h-15.5,name,ink,13,literal=True)
        self.graph(view,x,y+49,w,h-49-30)
        line=y+29
        for key,label,value,left in (('start','起步',self.curve[0],True),('end','到达',1-self.curve[2],False)):
            text=f'{round(value*100)}%'
            if self.field and self.field.kind==key:
                self.text_field(self.field,x if left else x+w-(w-8)/2,line-1,(w-8)/2,18)
                continue
            name=self.ui_text(label)
            size=self.measure(name)+6+self.measure(text)
            at=x if left else x+w-size
            lit=self.hot(at-3,line-2,size+6,19,key) or self.drag and self.sliding() and self.drag[1].side==key
            ui.txt(at,line+3,name,'side_text',13,literal=True)
            ui.txt(at+self.measure(name)+6,line+3,text,'win_active' if lit else 'graph_selected',13,literal=True)
        size=(w-18)/4
        for i,(label,op) in enumerate((('读取','read'),('储存','store'),('应用','apply'),('重置','reset'))):self.button(x+i*(size+6),y,size,24,label,op)

    def layout(self,view):
        """Where the handles stand: (command, key, handle), in the units of the plot."""
        from . import speed_influence,speed_ruler,value_grip
        gx,gy,gw,gh=self.plot
        low,high=self.span or easings.span(self.curve,self.mode=='speed')
        rise=gh/(high-low)
        spot=lambda t,v:(gx+gw*t,gy+(v-low)*rise)
        x1,y1,x2,y2=self.curve
        rows=[]
        if self.mode=='speed':
            pts=easings.samples(self.curve,True)
            pad,travel=speed_ruler(gw)
            for cmd,side,t,v,dt,dv in (('speedout',1,0,pts[0][1],x1,y1),('speedin',-1,1,pts[-1][1],1-x2,1-y2)):
                kx,ky=spot(t,v)
                rows.append((cmd,(kx,ky),(kx+side*(pad+speed_influence(1.,1.,dt,dv)*travel),ky)))
        else:
            for cmd,side,t,x,y in (('out',1,0,x1,y1),('in',-1,1,x2,y2)):
                kx,ky=spot(t,t)
                hx,hy=spot(x,y)
                dx,dy=value_grip(hx-kx,hy-ky,side)
                rows.append((cmd,(kx,ky),(kx+dx,ky+dy)))
        return spot,rise,rows

    def ink(self,view):
        """The colour the selected curve has in the timeline's own graph."""
        inks=getattr(view,'curve_inks',None) or {}
        return next((inks[k[:2]] for k in sorted(view.marked) if k[:2] in inks),'combined_curve')

    def graph(self,view,x,y,w,h):
        """The timeline's value or speed graph, for one move between two keys."""
        ui=self.ui
        ui.stamp(x+w/2,y+h/2,w,h,3,'side_well')
        gx,gy,gw,gh=self.plot=x+32,y+16,w-46,h-32
        speed=self.mode=='speed'
        if self.span:
            low,high=easings.span(self.curve,speed)
            self.span=min(low,self.span[0]),max(high,self.span[1])
        spot,rise,rows=self.layout(view)
        for i in range(5):ui.box(gx+gw*i/4,y+1,1/ui.unit,h-2,'graphgrid')
        base=10**math.floor(math.log10(34/rise))
        step=next(k*base for k in (1,2,5,10) if k*base*rise>=34)
        low=(y+3-spot(0,0)[1])/rise
        n=math.ceil(low/step)
        while True:
            at=spot(0,n*step)[1]
            if at>y+h-3:break
            ui.box(x+1,at,w-2,1/ui.unit,'graphgrid' if n else 'head')
            if at<y+h-14:
                mark=n*step*100
                text=f'{mark/1000:.4g}k' if abs(mark)>=10000 else f'{mark:.4g}'+('%' if n and abs(mark)<1000 else '')
                ui.txt(x+4,at+3,text,'label',12,literal=True)
            n+=1
        ui.line([spot(t,v) for t,v in easings.samples(self.curve,speed,round(gw),round(gh))],self.ink(view),1.25)
        for cmd,key,grip in rows:
            grabbed=self.held and self.held.cmd==cmd
            lit=grabbed or not self.drag and abs(self.mouse[0]-grip[0])<=7 and abs(self.mouse[1]-grip[1])<=7
            if grabbed:
                ui.box(grip[0],y+1,1/ui.unit,h-2,'win_guide')
                if not speed:ui.box(x+1,grip[1],w-2,1/ui.unit,'win_guide')
            ui.line([key,grip],'graph_wire_sel',.9)
            if speed:
                over=self.hot(key[0]-7,key[1]-7,14,14,'key',cmd)
                ui.dot(*key,3.2,'graph_active' if over else 'graph_selected')
            else:ui.dot(*key,3.2,'graph_selected')
            self.hits.append((grip[0]-7,grip[1]-7,14,14,('handle',cmd)))
            ui.stamp(*grip,7,7,3.5,(0.,0.,0.,0.),1.6,'graph_active' if lit else 'handle_selected')
        if self.held:
            drag=self.held
            text=''
            if speed:text=self.ui_text('速度')+f' {easings.ends(self.curve)[drag.incoming]*100:.4g}%'
            elif drag.angle is not None:text=self.ui_text('角度')+' %d°'%drag.angle
            if text:
                # Beside the point that is held, on the side with room.
                px,py=next(grip for cmd,_,grip in rows if cmd==drag.cmd)
                size=self.measure(text)+14
                tx=max(x+3,min(x+w-size-3,px-size/2))
                ty=py+11 if py+31<y+h else py-29
                ui.stamp(tx+size/2,ty+9,size,18,3,'floating',1/ui.unit,'tip_edge')
                ui.txt(tx+7,ty+4.5,text,'tip_text',12,literal=True)

    def library(self,x,y,w,h):
        ui=self.ui
        rows=easings.load()
        cell=(w+7)/self.columns
        size=cell-7
        for k,(name,curve) in enumerate(rows):
            line,col=divmod(k,self.columns)
            cx,cy=x+col*cell,y+h-(line+1)*self.CELL+3
            lit=self.hot(cx,cy,size,self.CELL-5,'use',k)
            on=k==self.picked
            box=cy+16
            ui.stamp(cx+size/2,box+22,size,44,3,'side_button' if lit else 'side_well',1.6 if on else 1/ui.unit,'win_choice' if on else 'side_rule')
            pts=easings.samples(curve,self.mode=='speed')
            low,high=min(0.,*(v for _,v in pts)),max(.5,*(v for _,v in pts))
            def spot(t,v):return cx+7+(size-14)*t,box+7+30*max(-.06,min(1.06,(v-low)/(high-low)))
            ui.box(cx+7,spot(0,0)[1],size-14,1/ui.unit,'side_rule')
            ui.line([spot(t,v) for t,v in pts],'win_active' if lit or on else 'side_text',1.6)
            shown=self.ui_text(name)
            ui.txt(cx+max(1,(size-self.measure(shown))/2),cy+3,shown,'win_active' if lit or on else 'side_text',12,size-1,literal=True)
            if lit and not self.field:
                over=self.hot(cx+size-20,box+25,17,17,'drop',k)
                ui.rounded(cx+size-20,box+25,17,17,'tag_b' if over else 'side_button',3)
                for d in (-1,1):ui.line([(cx+size-15,box+33.5-3.5*d),(cx+size-8,box+33.5+3.5*d)],'win_active',1.4)
        if self.gone:
            text=self.ui_text('已删除')+f'「{self.ui_text(self.gone[1][0])}」'
            ui.txt(x,y+6,text,'side_muted',12,w-70,literal=True)
            self.button(x+min(w-58,self.measure(text)+8),y,54,21,'撤销','back')

    # ---- input

    def shortcut(self,view,ctx,key):
        if key!='DEL' or self.picked<0:return False
        self.remove(view,self.picked)
        return True

    def click(self,view,ctx,hit,e,x,y):
        op,*rest=hit
        rows=easings.load()
        if op in ('handle','key'):
            from . import EaseDrag,GraphMotion
            grip=EaseDrag(self.curve,rest[0],self.plot[2],self.layout(view)[1])
            motion=GraphMotion(x,y)
            # A key only moves up and down here: that is the speed at it.
            if op=='key':motion.axis='Y'
            self.span=easings.span(self.curve,self.mode=='speed')
            self.drag=grip,motion,self.curve
            self.freed=None
            self.live=easings.hold(view,ctx)
        elif op=='mode':
            self.show(rest[0])
            remember(ctx,graph=rest[0])
        elif op in self.SLIDERS:
            # A drag changes the number, a click types it.
            self.drag='slide',SimpleNamespace(side=op,x=x,first=x,value=float(self.percent(op)),moved=False,shift=False,start=self.curve)
            self.live=easings.hold(view,ctx)
        elif op=='read':
            from . import CHANNEL_ERRORS
            try:
                self.curve=easings.capture(view,ctx)
                self.picked=-1
            except CHANNEL_ERRORS as exc:view.say(str(exc))
        elif op=='store':self.store(view)
        elif op=='apply':easings.apply(view,ctx,self.curve,once=True)
        elif op=='reset':
            self.curve=self.PLAIN
            self.picked=-1
            if view.marked:easings.apply(view,ctx,self.curve)
        elif op=='drop':self.remove(view,rest[0])
        elif op=='back' and self.gone:
            at,row=self.gone
            rows.insert(min(at,len(rows)),row)
            if self.save(view,rows):
                self.picked=min(at,len(rows)-1)
                self.gone=None
        elif op=='use' and rest[0]<len(rows):
            self.picked=rest[0]
            self.curve=rows[rest[0]][1]
            if e.value=='DOUBLE_CLICK':self.ask_name(view,rest[0])
            elif view.marked:easings.apply(view,ctx,self.curve)

    def ask_name(self,view,index):
        rows=easings.load()
        spot=next((h for h in self.hits if h[4]==('use',index)),None)
        if not spot or not 0<=index<len(rows):return
        name=rows[index][0]
        def done(text):
            rows=easings.load()
            if not text.strip() or index>=len(rows) or rows[index][0]!=name:return
            rows[index]=(text.strip()[:40],rows[index][1])
            self.save(view,rows)
        native_text.ask(view,name,min(spot[0],self.rect[0]+self.rect[2]-164),spot[1]+7,spot[2],done)

    def percent(self,side):return round((self.curve[0] if side=='start' else 1-self.curve[2])*100)

    def slide(self,view,ctx,e,x):
        held=self.drag[1]
        if not held.moved:
            if abs(x-held.first)<3:return
            held.moved=True
            self.span=easings.span(self.curve,self.mode=='speed')
        held.value=max(1.,min(100.,held.value+(x-held.x)*(.2 if e.alt else 1)))
        held.x=x
        # Shift often comes up just before the button. Only a further move lets go of the steps.
        if e.type=='MOUSEMOVE' or e.value=='PRESS':held.shift=e.shift
        value=max(1,round(held.value/5)*5) if held.shift else round(held.value)
        curve=easings.influence(held.start,held.side,value/100)
        if curve==self.curve:return
        self.curve=curve
        self.picked=-1
        if self.live:easings.apply(view,ctx,curve,final=False)

    KEYS='MOUSEMOVE','X','Y','LEFT_CTRL','RIGHT_CTRL','LEFT_SHIFT','RIGHT_SHIFT'

    def dragging(self,view,ctx,e,x,y):
        # Shift, Ctrl, Alt, X and Y work as in the timeline's graph, also while the mouse rests.
        if e.type in self.KEYS and e.type!='MOUSEMOVE':self.follow(view,ctx,e,x,y)
        return super().dragging(view,ctx,e,x,y)

    def follow(self,view,ctx,e,x,y):
        if self.sliding():
            self.slide(view,ctx,e,x)
            return
        from . import snap_step
        grip,motion,start=self.drag
        done=e.type=='LEFTMOUSE'
        delta=motion.update(e,x,y,e.alt)
        grip.precise=motion.precise
        grip.snap=grip.snapped if done else snap_step(e)
        if e.ctrl:
            grip.mirror=True
            self.freed=None
        elif grip.mirrored:
            # Ctrl often comes up just before the button. Only a further move means one side again.
            if self.freed is None:self.freed=x,y
            grip.mirror=done or math.hypot(x-self.freed[0],y-self.freed[1])<6
        if delta==grip.last and grip.snap==grip.snapped and grip.mirror==grip.mirrored:return
        grip.move(*delta)
        self.curve=easings.clean(grip.curve) if grip.changed else start
        self.picked=-1
        if self.live:easings.apply(view,ctx,self.curve,final=False)

    def release(self,view,ctx,cancel):
        start=self.drag[1].start if self.sliding() else self.drag[2]
        if self.sliding() and not self.drag[1].moved and not cancel:self.type(view,self.drag[1].side,str(self.percent(self.drag[1].side)))
        self.span=None
        if cancel:
            self.curve=start
            easings.let_go(view,ctx,self.live)
        elif self.live and self.curve!=start:easings.apply(view,ctx,self.curve)
        self.live=[]

    def accept(self,view,ctx,field,text):
        if ',' in text or '，' in text:self.curve=easings.parse(text)
        else:self.curve=easings.influence(self.curve,field.kind,float(text.rstrip('%％'))/100)
        self.picked=-1
        if view.marked:easings.apply(view,ctx,self.curve)

    # ---- the shelf

    def save(self,view,rows):
        try:easings.save(rows)
        except OSError as exc:
            view.say('曲线库无法写入：'+str(exc))
            return False
        return True

    def store(self,view):
        rows=easings.load()
        names={n for n,_ in rows}
        n=1
        while f'曲线 {n}' in names:n+=1
        rows.append((f'曲线 {n}',self.curve))
        if not self.save(view,rows):return
        self.picked=len(rows)-1
        self.gone=None
        self.scroll=9999
        # Its place on the shelf is only known once it is drawn.
        window,area,region=view.win,view.area,view.reg
        area.tag_redraw()
        def later():
            from . import runner
            if runner is view and self.shelf.shown:
                with bpy.context.temp_override(window=window,area=area,region=region):self.ask_name(view,len(easings.load())-1)
        bpy.app.timers.register(later,first_interval=.08)

    def remove(self,view,index):
        rows=easings.load()
        if not 0<=index<len(rows):return
        row=rows.pop(index)
        if not self.save(view,rows):return
        self.gone=index,row
        self.field=None
        self.picked=-1 if self.picked==index else self.picked-(self.picked>index)

    def menu(self,view,ctx,hit):
        rows=easings.load()
        if hit[0] not in ('use','drop') or hit[1]>=len(rows):return
        index=hit[1]
        def draw(menu,context):
            for cmd,label in (('rename','改名'),('replace','用左边的曲线覆盖')):
                menu.layout.operator('pm.command',text=label).cmd='curve:'+json.dumps([cmd,index])
            if index:menu.layout.operator('pm.command',text='往前移').cmd='curve:'+json.dumps(['up',index])
            if index+1<len(rows):menu.layout.operator('pm.command',text='往后移').cmd='curve:'+json.dumps(['down',index])
            menu.layout.separator()
            menu.layout.operator('pm.command',text='删除这条曲线').cmd='curve:'+json.dumps(['delete',index])
        view.set_divider_cursor(False)
        view.open_menu(draw)

    def command(self,view,ctx,text):
        op,index=json.loads(text)
        rows=easings.load()
        if index>=len(rows):return
        if op=='rename':
            self.ask_name(view,index)
            return
        if op=='delete':
            self.remove(view,index)
            return
        if op=='replace':rows[index]=(rows[index][0],self.curve)
        else:
            other=index+(-1 if op=='up' else 1)
            if not 0<=other<len(rows):return
            rows[index],rows[other]=rows[other],rows[index]
            self.picked=other
        self.save(view,rows)


class Align(Page):
    key,tab='align','对齐'
    panels=('alignment','对齐'),('alignment_demo','效果预览')
    MODES=(('CAMERA','摄像机'),('WORLD','世界'))
    TARGETS={'PICTURE':'画面','WORLD':'原点','SELECTION':'选区','ACTIVE':'最后选中'}
    # Same four actions in every row. Top comes first in the shot.
    CAMERA=(('水平','左边','右边'),('垂直','顶边','底边'),('远近','最近','最远'))
    WORLD=(('X','左侧','右侧'),('Y','前侧','后侧'),('Z','底部','顶部'))
    SHAPES=((28,113,48,42),(96,8,40,40),(232,51,34,34))

    def setup(self,saved):
        old=saved.get('target')
        mode=saved.get('align_mode')
        self.mode=mode if mode in ('CAMERA','WORLD') else 'WORLD' if old=='WORLD' else 'CAMERA'
        if not bpy.context.scene.camera:self.mode='WORLD'
        self.targets={}
        for space,default in (('CAMERA','PICTURE'),('WORLD','WORLD')):
            target=saved.get('align_'+space,old)
            if target in (default,'SELECTION','ACTIVE'):self.targets[space]=target

    def target(self,view):
        # First use in world space: one object can go to the origin, a group
        # normally aligns within its bounds. Explicit choices always win.
        default='PICTURE' if self.mode=='CAMERA' else 'SELECTION' if len(view.layers)>1 else 'WORLD'
        return self.targets.get(self.mode,default)

    def tall(self,panel,w):
        return 161 if panel=='alignment' else min(94,round(w*.33))

    def paint(self,view,ui,x,w,H,mouse):
        self.demo=self.hovered=None
        super().paint(view,ui,x,w,H,mouse)
        # The preview can be dragged above the buttons.
        if self.demo:self.stage(*self.demo,self.target(view),self.hovered)

    def mode_button(self,x,y,w,mode,label):
        ui=self.ui
        on=mode==self.mode
        lit=self.hot(x,y,w,23,'mode',mode)
        ui.rounded(x,y,w,23,'win_choice' if on else 'side_hover' if lit else 'side_button',3)
        ink='win_active' if on or lit else 'side_text'
        name=self.ui_text(label)
        cx=x+(w-self.measure(name)-19)/2+6.5
        cy=y+11.5
        if mode=='CAMERA':
            ui.stamp(cx-2,cy,9,8,1.5,(0,0,0,0),1.25,ink)
            ui.line([(cx+2,cy+1),(cx+6.5,cy+3.8),(cx+6.5,cy-3.8),(cx+2,cy-1)],ink,1.25)
        else:
            for radius in (6,2.6):
                ui.line([(cx+radius*math.cos(i*math.pi/12),cy+6*math.sin(i*math.pi/12)) for i in range(25)],ink,1.1)
            ui.line([(cx-6,cy),(cx+6,cy)],ink,1.1)
        ui.txt(cx+12.5,cy-4.5,name,ink,13,literal=True)

    def body(self,view,panel,x,y,w,h):
        if panel=='alignment_demo':
            self.demo=x,y,w,h
            return
        ui=self.ui
        camera=self.mode=='CAMERA'
        half=(w-1)/2
        for i,(mode,label) in enumerate(self.MODES):
            self.mode_button(x+i*(half+1),y+h-23,half,mode,label)
        lead=32
        cy=y+h-40
        ui.centered(x+13,cy,'基准','side_muted')
        unit=(w-lead-2)/3
        target=self.target(view)
        for i,k in enumerate(('PICTURE' if camera else 'WORLD','SELECTION','ACTIVE')):
            self.button(x+lead+i*(unit+1),cy-11,unit,22,self.TARGETS[k],'target',k,on=k==target)
        ui.box(x,y+104,w,1/ui.unit,'side_rule')
        def action(left,bottom,width,name,op):
            if self.button(left,bottom,width,22,name,'align',op):self.hovered=op
        cell=(w-lead-8)/4
        for i,(axis,lo,hi) in enumerate(self.CAMERA if camera else self.WORLD):
            at=y+77-i*26
            if camera:
                ui.centered(x+13,at+11,axis,'side_text')
                first,mid,last,spread=arrange.SHOT_ROWS[i]
                if i==1:first,last=last,first
            else:
                from . import fade
                ink='axis_'+axis.lower()
                ui.stamp(x+13,at+11,19,19,10,fade(ink,.18),1,fade(ink,.7))
                ui.centered(x+13,at+11,axis,'side_text')
                first,mid,last,spread=arrange.WORLD_ROWS[i]
                lo,hi='− '+lo,hi+' +'
            action(x+lead,at,cell,lo,first)
            action(x+lead+cell+1,at,cell,'居中',mid)
            action(x+lead+2*cell+2,at,cell,hi,last)
            action(x+w-cell,at,cell,'等距',spread)
        action(x,y,w,'正中间' if camera else '三轴居中','middle' if camera else 'xyzmid')

    def click(self,view,ctx,hit,e,x,y):
        op,key,*_=hit
        if op=='mode':
            if key=='CAMERA' and not ctx.scene.camera:
                view.say('场景里还没有活动摄像机')
                return
            self.mode=key
            self.hits.clear()   # Ignore stale axis buttons until the new mode is painted.
            view.area.tag_redraw()
            remember(ctx,align_mode=key)
        elif op=='target':
            self.targets[self.mode]=key
            remember(ctx,**{'align_'+self.mode:key})
        elif op=='align':
            arrange.align(view,ctx,key,self.target(view),self.mode)

    def stage(self,x,y,w,h,target,op):
        """A schematic only. Hovering never evaluates or moves scene objects."""
        ui=self.ui
        camera=self.mode=='CAMERA'
        rows=[list(r) for r in self.SHAPES]
        axes,kind=arrange.ALIGNMENT[op] if op else ((),None)
        if op:target=arrange.reference(op,target)
        ref=rows[-1:] if target=='ACTIVE' else rows
        guides=[]
        # Show the acted-on axis in elevation. For depth, look from the side.
        vertical=axes==((1,) if camera else (2,))
        for d in ((0,1) if len(axes)>1 else (int(vertical),) if op else ()):
            if kind=='spread':
                a,b,c=sorted(rows,key=lambda r:r[d]+r[d+2]/2)
                b[d]=(a[d]+a[d+2]+c[d]-b[d+2])/2
                continue
            if target=='PICTURE':lo,hi=0,(300,168)[d]
            elif target=='WORLD':lo=hi=(150,84)[d]
            else:lo,hi=min(r[d] for r in ref),max(r[d]+r[d+2] for r in ref)
            f={'low':0,'mid':.5,'high':1}[kind]
            aim=lo+(hi-lo)*f
            guides.append((d,aim))
            for r in rows[:-1] if target=='ACTIVE' else rows:r[d]=aim-f*r[d+2]
        k=min((w-8)/300,(h-6)/168)
        ox=x+(w-300*k)/2
        oy=y+(h-168*k)/2
        def at(a,b):return ox+a*k,oy+b*k
        ui.rounded(x,y,w,h,'side_well',3)
        if target=='WORLD':
            for a,b in ((0,84),(150,0)):ui.line([at(a,b),at(300-a,168-b)],'side_line',1)
            ui.dot(*at(150,84),2,'side_muted')
        elif target!='ACTIVE':
            if target=='PICTURE':a,b,c,d=0,0,300,168
            else:
                a,b=min(r[0] for r in rows),min(r[1] for r in rows)
                c,d=max(r[0]+r[2] for r in rows),max(r[1]+r[3] for r in rows)
            ui.stamp(*at((a+c)/2,(b+d)/2),(c-a)*k,(d-b)*k,0,(0,0,0,0),1/ui.unit,'win_guide',kind=(-4,0))
        for i,(px,py,pw,ph) in enumerate(rows):
            ink=TAGS[i]
            if i==0:polygon(ui,[at(px,py),at(px+pw,py),at(px+pw/2,py+ph)],ink)
            elif i==1:ui.dot(*at(px+pw/2,py+ph/2),pw*k/2,ink)
            else:ui.stamp(*at(px+pw/2,py+ph/2),pw*k,ph*k,1,ink,1.5 if target=='ACTIVE' else 0,'win_active')
        for d,pos in guides:
            p,q=((0,pos),(300,pos)) if d else ((pos,0),(pos,168))
            ui.line([at(*p),at(*q)],'win_guide' if camera else 'axis_'+'xyz'[axes[0] if len(axes)==1 else 2*d],1.25)


class Stagger(Page):
    key,tab='stagger','错帧'
    panels=('stagger','错帧'),
    CELL=68
    SLIDERS='step',
    def sliding(self):return True
    def setup(self,saved):
        step=saved.get('step',3)
        self.step=max(-999,min(999,int(step))) if isinstance(step,(int,float)) else 3
        self.keys_only=bool(saved.get('keys_only'))

    def tall(self,panel,w):return 24+8+2*self.CELL+7+8+24

    def body(self,view,panel,x,y,w,h):
        ui=self.ui
        inner,left,at=w,x,y+h-24
        if self.field:self.text_field(self.field,left,at,inner,24)
        else:
            lit=self.hot(left,at,inner,24,'step')
            ui.rounded(left,at,inner,24,'side_hover' if lit else 'side_button',3)
            full=min(1,abs(self.step)/12)*inner
            if full>4:ui.rounded(left,at,full,24,'win_choice',3)
            ui.txt(left+9,at+7.5,'每层间隔','win_active',13)
            text=f'{self.step} '+self.ui_text('帧')
            ui.txt(left+inner-9-self.measure(text),at+7.5,text,'win_active',13,literal=True)
        at-=8
        gap=7
        cw,ch=(inner-gap)/2,self.CELL
        for i,(key,label,offsets) in enumerate(STAGGER):
            line,col=divmod(i,2)
            cx,cy=left+col*(cw+gap),at-(line+1)*ch-line*gap
            self.card(cx,cy,cw,ch,label,'stagger',key)
            long=cw*.42
            pace=0 if key=='align' else max(-1.,min(1.,self.step/6))*(cw-long-20)/2
            first=cx+(cw-long)/2-pace
            for j,n in enumerate(offsets):ui.rounded(first+n*pace,cy+ch-18-j*12,long,7,TAGS[j],2)
        half=(inner-6)/2
        for i,(value,label) in enumerate(((False,'移动整个图层'),(True,'只移动关键帧'))):
            self.button(left+i*(half+6),y,half,24,label,'keys_only',value,on=self.keys_only==value)

    def change(self,value):self.step=max(-999,min(999,value))
    def wheel(self,ctx,step,hit):
        if hit!=('step',):return False
        self.change(self.step+step)
        remember(ctx,step=self.step)
        return True

    def click(self,view,ctx,hit,e,x,y):
        op,*rest=hit
        if op=='step':self.drag='step',x,y,self.step
        elif op=='keys_only':
            self.keys_only=rest[0]
            remember(ctx,keys_only=self.keys_only)
        elif op=='stagger':arrange.stagger(view,ctx,rest[0],self.step,self.keys_only)

    def follow(self,view,ctx,e,x,y):
        _,ox,oy,start=self.drag
        if abs(x-ox)>=3 or self.step!=start:self.change(start+round((x-ox)/8))

    def release(self,view,ctx,cancel):
        start=self.drag[3]
        if cancel:self.step=start
        elif self.step==start:self.type(view,'step',str(self.step))
        else:remember(ctx,step=self.step)

    def accept(self,view,ctx,field,text):
        self.change(int(round(float(text))))
        remember(ctx,step=self.step)


class Nulls(Page):
    key,tab='nulls','空对象'
    panels=('nulls','空对象'),
    def tall(self,panel,w):return 77

    def body(self,view,panel,x,y,w,h):
        ui=self.ui
        gap=7
        cw=(w-gap)/2
        def null(px,py,size):
            ui.stamp(px,py,size,size,.5,(0.,0.,0.,0.),1.4,'object_icon')
            for dx,dy in ((size*.22,0),(0,size*.22)):ui.line([(px-dx,py-dy),(px+dx,py+dy)],'object_icon',1.2)
        for i,(key,label) in enumerate(NULLS):
            cx=x+i*(cw+gap)
            self.card(cx,y,cw,h,label,'null',key)
            mid=y+(h+17)/2
            left=cx+cw/2-31
            # One null beside all three layers, or one beside each.
            if key=='one':null(left+7,mid,14)
            for j in range(3):
                at=mid+(1-j)*15
                if key=='each':null(left+7,at,10)
                ui.rounded(left+22,at-4,40,8,TAGS[j],2)

    def click(self,view,ctx,hit,e,x,y):
        if hit[0]=='null':view.command(ctx,'controller' if hit[1]=='one' else 'controller:each')


PAGES={c.key:c for c in (Curves,Align,Stagger,Nulls)}

class Shelf:
    """The sidebar: the open tab, its width, and the arrow that is left when it is closed."""
    def __init__(self):
        self.pages={}
        self.shown=False
        self.tab='curves'
        self.wide=WIDE
        self.folded=set()
        self.drag=None       # ('edge' or 'pan', start of the mouse, value at the start)
        self.edge=self.over=self.loaded=False
        self.left=self.full=0.
        self.floor=0.        # Bottom of the last panel. The timeline has the room under it
        self.top=0.          # The ruler starts here
        self.order={}        # Tab: names of its panels from the top
        self.tabs=[]
        self.arrow=0,0,0,0
        self.moved=-math.inf # When it was opened or closed by hand
        self.out=0.          # How far it is out in this drawing

    def load(self,ctx):
        if self.loaded:return
        self.loaded=True
        saved=remembered(ctx)
        if saved.get('tab') in PAGES:self.tab=saved['tab']
        if isinstance(saved.get('wide'),(int,float)):self.wide=max(WIDE,min(440,saved['wide']))
        if isinstance(saved.get('folded'),list):self.folded={v for v in saved['folded'] if isinstance(v,str)}
        if isinstance(saved.get('order'),dict):self.order={k:[n for n in v if isinstance(n,str)] for k,v in saved['order'].items() if isinstance(v,list)}
        if saved.get('shown') is True:self.turn(ctx,True,self.tab)

    @property
    def page(self):return self.pages.get(self.tab)
    @property
    def windows(self):return [self.page] if self.shown else []
    def get(self,key):return self.page if self.shown and self.tab==key else None

    @property
    def sliding(self):return time.monotonic()-self.moved<SLIDE

    def reach(self):
        """0 closed, 1 open. In between the same curve as ED_region_blend_alpha."""
        if not self.sliding:return float(self.shown)
        at=(time.monotonic()-self.moved)/SLIDE
        if not self.shown:at=max(0.,.9-STEP-at)
        return at*(2-at)

    def turn(self,ctx,shown,tab=None,slide=False):
        if slide and shown!=self.shown:
            self.moved=time.monotonic()
            if not bpy.app.timers.is_registered(step):bpy.app.timers.register(step,first_interval=STEP)
        self.shown,self.tab=shown,tab or self.tab
        self.drag=None
        if self.tab not in self.pages:self.pages[self.tab]=PAGES[self.tab](self,ctx)

    def reserve(self,ctx,full,top):
        """How much of the timeline's width the sidebar takes. A narrow timeline keeps its own width."""
        self.load(ctx)
        self.full,self.top=full,top
        self.left=full-min(self.wide,full)
        self.floor=max(0.,top-self.page.total(full-self.left-11-TABS)+GAP) if self.shown else 0.
        self.out=self.reach()
        return self.wide*self.out if full-self.wide>=460 else 0

    def pointer(self,x,y):
        return self.page.pointer(x,y) if self.shown and not self.drag and (self.page.drag or self.inside(x,y)) else None

    def inside(self,x,y):
        """Only the panels and the tabs. Around them is timeline."""
        if self.shown:
            if y>=self.top or not self.left<=x<self.full:return False
            if x>=self.full-TABS:return any(low<=y<high for low,high,_ in self.tabs)
            return y>=self.floor and self.left+4<=x<self.full-TABS-3
        a,b,w,h=self.arrow
        return a<=x<a+w and b<=y<b+h

    def fold(self,ctx,name):
        self.folded^={name}
        remember(ctx,folded=sorted(self.folded))

    def paint(self,view,ui,top):
        mouse=getattr(view,'mouse',(-1,-1))
        if view.popup or view.drag:mouse=-1,-1
        self.tabs=[]
        if not self.shown and not self.out:
            # Left of the scrollbar, which keeps its whole length.
            self.arrow=x,y,w,h=view.R-15,top-31,15,24
            lit=self.inside(*mouse)
            ui.stamp(x+w/2,y+h/2,w,h,corner(),'side_hover' if lit else 'side_panel',1/ui.unit,'side_line')
            ui.line([(x+9.5,y+h/2+4),(x+5.5,y+h/2),(x+9.5,y+h/2-4)],'win_active' if lit else 'side_text',1.5)
            ui.hit(x,y,w,h,'toolbox')
            return
        self.arrow=0,0,0,0
        from . import veil
        # Coming and going it fades and moves along the edge of the timeline, like the sidebar of the 3D view.
        with veil(self.out):self.paint_open(view,ui,top,mouse,(self.full-self.left)*(1-self.out))

    def paint_open(self,view,ui,top,mouse,shift):
        x,w=self.left+shift,self.full-self.left
        if self.drag or not self.inside(*mouse):mouse=-1,-1
        if self.shown:ui.hit(x+6,self.floor,w-11-TABS,top-self.floor,'toolbox')
        # A scrolled page must not run over the ruler.
        import gpu
        clip=self.page.total(w-11-TABS)>top
        if clip:
            a,b,c,_=gpu.state.scissor_get()
            old=gpu.state.scissor_get()
            gpu.state.scissor_test_set(True)
            gpu.state.scissor_set(a,b,c,round(top*ui.unit))
        try:self.page.paint(view,ui,x+6,w-6-5-TABS,top,mouse)
        finally:
            if clip:
                gpu.state.scissor_set(*old)
                gpu.state.scissor_test_set(False)
        # The tabs of Blender's sidebars: panel_category_tabs_draw_all in interface_panel.cc.
        from . import rgb
        at=top-6
        tx,tw=self.full-TABS+shift,TABS-4/ui.unit
        round_=corner('wcol_tab')
        for key,cls in PAGES.items():
            text=language.native(cls.tab)
            tall=self.page.measure(text)+12+4/ui.unit
            on=key==self.tab
            lit=not on and tx<=mouse[0]<self.full and at-tall<=mouse[1]<at
            ui.stamp(tx+tw/2,at-tall/2,tw,tall,round_,'tab_on' if on else 'tab_hover' if lit else 'tab',1/ui.unit,'tab_edge_on' if on else 'tab_edge')
            blf.enable(ui.font,blf.ROTATION)
            try:
                blf.rotation(ui.font,-math.pi/2)
                blf.color(ui.font,*rgb('tab_text_on' if on or lit else 'tab_text'))
                blf.position(ui.font,round((tx+tw/2-4)*ui.unit),round((at-6)*ui.unit)-2,0)
                blf.draw(ui.font,text)
            finally:
                blf.rotation(ui.font,0)
                blf.disable(ui.font,blf.ROTATION)
            if self.shown:
                self.tabs.append((at-tall,at,key))
                ui.hit(tx,at-tall,tw,tall,'toolbox')
            at-=tall+4

    def event(self,view,ctx,e,x,y):
        k=e.type
        press=k=='LEFTMOUSE' and e.value in ('PRESS','DOUBLE_CLICK')
        over,self.over=self.over,self.inside(x,y) and k!='WINDOW_DEACTIVATE'
        if over and not self.over:view.area.tag_redraw()
        if not self.shown:
            if not self.over or k not in STILL:return False
            if press:toggle(view,ctx)
            return True
        page=self.page
        if self.drag:
            kind,start,value=self.drag
            stop=e.value=='RELEASE' and k in ('LEFTMOUSE','MIDDLEMOUSE')
            if k in ('ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'):
                if kind=='edge':self.wide=value
                elif kind=='pan':page.scroll=value
                else:self.order[page.key]=start
                self.drag=None
            elif k=='MOUSEMOVE' or stop:
                if kind=='edge':self.wide=round(max(WIDE,min(440,max(WIDE,self.full-460),value+start-x)))
                elif kind=='pan':page.scroll=max(0,min(page.extra,value+y-start))
                else:self.carry(page,value,y)
                if stop:
                    self.drag=None
                    if kind=='edge' and self.wide!=value:remember(ctx,wide=self.wide)
                    elif kind=='order':remember(ctx,order=self.order)
            self.edge=bool(self.drag and self.drag[0]=='edge')
            return True
        edge,self.edge=self.edge,not page.drag and abs(x-self.left-6)<=4 and self.floor<=y<self.top
        if edge and not self.edge:view.set_divider_cursor(False)
        if self.edge and k in STILL:
            if press:self.drag='edge',x,self.wide
            return True
        grip=next((h[4][1] for h in reversed(page.hits) if h[4][0]=='grip' and h[0]<=x<h[0]+h[2] and h[1]<=y<h[1]+h[3]),None) if press and self.over and not page.drag else None
        if grip:
            self.drag='order',[n for n,_ in page.stack],grip
            return True
        if press and self.over and x>=self.full-TABS and not page.drag:
            if page.field and not page.commit(view,ctx):page.field=None
            key=next((key for low,high,key in self.tabs if low<=y<high),None)
            if key:toggle(view,ctx,key)
            return True
        if k=='MIDDLEMOUSE' and e.value=='PRESS' and self.over and not page.drag:
            self.drag='pan',y,page.scroll
            return True
        if page.event(view,ctx,e,x,y):return True
        return self.over and k in STILL

    def carry(self,page,name,y):
        """Move a panel by its dots: it changes places once the pointer is past the middle of the next one."""
        names=[n for n,_ in page.stack]
        i=names.index(name)
        spots={n:(low,high) for n,low,high in page.spots}
        if name not in spots:return
        size=spots[name][1]-spots[name][0]
        if i and y>spots[names[i-1]][1]-size/2 and y>spots[name][1]:j=i-1
        elif i+1<len(names) and y<spots[name][0] and y<spots[names[i+1]][0]+size/2:j=i+1
        else:return
        names[i],names[j]=names[j],names[i]
        self.order[page.key]=names
        page.spots=[]     # Stale until the next drawing

    def command(self,view,ctx,text):
        if self.get('curves'):self.page.command(view,ctx,text)


def step():
    """Redraw while the sidebar moves, and once more when it has arrived."""
    from . import runner
    if not runner:return None
    try:runner.reg.tag_redraw()
    except ReferenceError:return None
    return STEP if runner.toolbox.sliding else None

def toggle(view,ctx,key=None):
    """Open the sidebar at a tab. The tab that is already open closes it."""
    shelf=view.toolbox
    page=shelf.page
    if page and page.drag:return
    if page and page.field and not page.commit(view,ctx):page.field=None
    shelf.turn(ctx,not shelf.shown or bool(key and key!=shelf.tab),key,slide=True)
    remember(ctx,shown=shelf.shown,tab=shelf.tab)
    view.set_divider_cursor(False)
    view.area.tag_redraw()
