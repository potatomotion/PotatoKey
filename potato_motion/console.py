"""The effect search bar, its settings, and snapshots of the 3D view.

The bar opens in the timeline and in the 3D view. Snapshots are plain PNG files in one folder;
their frame and scene are stored inside, so the window can list them again later."""
import hashlib
import json
import math
import os
import re
import shutil
import struct
import tempfile
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import blf
import bpy
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader
from . import effect_menu,effects,grab,icons,language,toolbox

QUICK={'1':'BEVEL','2':'SOLIDIFY','3':'DISPLACE','4':'ARRAY'}
DIGITS={k:str(i) for i,name in enumerate('ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE'.split(),1) for k in (name,f'NUMPAD_{i}')}
TOOLS=(('shot','拍一张快照'),('gallery','看快照'),('export','导出当前画面'),('settings','设置'))
session=uuid.uuid4().hex
gallery=None      # The open snapshot window
bars=set()        # Search bars open in a 3D view
worker=None       # Reads and writes pictures while Blender goes on
pending=None      # The snapshot being taken


# ---- settings

def settings(ctx):
    from . import layout_setting
    try:data=json.loads(layout_setting(ctx.preferences,'console') or '{}')
    except ValueError:data={}
    if not isinstance(data,dict):data={}
    quick=data.get('quick')
    hidden=data.get('hidden')
    return dict(quick={k:v for k,v in quick.items() if k in set(DIGITS.values()) and isinstance(v,str)} if isinstance(quick,dict) else dict(QUICK),
                hidden=[v for v in hidden if isinstance(v,str)] if isinstance(hidden,list) else [],
                folder=data['folder'] if isinstance(data.get('folder'),str) else '')

def store(ctx,**values):
    from . import layout_setting
    layout_setting(ctx.preferences,'console',json.dumps({**settings(ctx),**values}))
    redraw(ctx)

def redraw(ctx):
    for w in ctx.window_manager.windows:
        for a in w.screen.areas:
            if a.type in ('VIEW_3D','DOPESHEET_EDITOR'):a.tag_redraw()

def entry(key):return next((e for e in (*effects.table(),*effects.own_groups()) if e.key==key),None)
def caption(e):return e.en if language.current(bpy.context)=='EN' else e.zh

def shortcut(ctx):
    """The key as the user has it now. Blender keeps changes to it with its own preferences."""
    for config in (ctx.window_manager.keyconfigs.user,ctx.window_manager.keyconfigs.addon):
        keymap=config.keymaps.get('Object Mode') if config else None
        item=next((i for i in keymap.keymap_items if i.idname=='pm.search'),None) if keymap else None
        if item:return item
    return None

def pressed(ctx,e):
    item=shortcut(ctx)
    return bool(item and item.active and item.type==e.type and
                (item.any or (bool(item.shift),bool(item.ctrl),bool(item.alt),bool(item.oskey))==(e.shift,e.ctrl,e.alt,e.oskey)))


# ---- drawing

class Pen:
    """The few shapes the windows need, from the timeline's own drawing functions."""
    def __init__(self,unit,font,stamp,txt,line,dot):
        from . import rgb
        self.unit,self.font,self.stamp,self.txt,self.line,self.dot=unit,font,stamp,txt,line,dot
        self.ink=rgb
    def box(self,x,y,w,h,col):self.stamp(x+w/2,y+h/2,w,h,0,col)
    def rounded(self,x,y,w,h,col,r=3):self.stamp(x+w/2,y+h/2,w,h,r,col)
    def measure(self,text,size=11):
        blf.size(self.font,round(size*self.unit))
        return blf.dimensions(self.font,text)[0]/self.unit
    def centered(self,cx,cy,text,col):
        text=language.native(text)
        self.txt(cx-self.measure(text)/2,cy-4.5,text,col,13,literal=True)
    def large(self,x,y,text,col,size,room=0):
        from . import rgb
        blf.size(self.font,round(size*self.unit))
        while room and text and blf.dimensions(self.font,text)[0]>room*self.unit:text=text[:-1]
        blf.color(self.font,*rgb(col))
        blf.position(self.font,round(x*self.unit),round(y*self.unit),0)
        blf.draw(self.font,text)

_gpu=None
def canvas(ctx,region):
    """A pen for a region that is not the timeline."""
    global _gpu
    from . import theme,rgb,ui_shape_batch,ui_batches
    unit=theme(ctx)
    if not _gpu:_gpu=ui_shape_batch(),ui_batches()
    (shape,quad),(_,pen,_,stroke,_)=_gpu
    projection=gpu.matrix.get_projection_matrix()@gpu.matrix.get_model_view_matrix()
    viewport=gpu.state.viewport_get()[2:]
    def ink(col):
        # The 3D view draws into a linear buffer. Blender's own shaders convert by themselves.
        r,g,b,a=rgb(col)
        return *(v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in (r,g,b)),a
    def blended(draw):
        old=gpu.state.blend_get()
        try:
            gpu.state.blend_set('ALPHA')
            draw()
        finally:gpu.state.blend_set(old)
    def stamp(cx,cy,w,h,r,col,border=0,edge=None,kind=(0,0)):
        if w<=0 or h<=0:return
        def draw():
            shape.bind()
            shape.uniform_float('mvp',projection)
            shape.uniform_float('rect',(cx*unit,cy*unit,w*unit/2,h*unit/2))
            shape.uniform_float('style',(min(w/2,h/2,r)*unit,border*unit,*kind))
            shape.uniform_float('fillCol',ink(col))
            shape.uniform_float('edgeCol',ink(edge or col))
            quad.draw(shape)
        blended(draw)
    def line(points,col,width=1.15):
        def draw():
            pen.bind()
            pen.uniform_float('viewportSize',viewport)
            pen.uniform_float('lineWidth',max(1.2,width*unit))
            pen.uniform_bool('lineSmooth',(True,))
            pen.uniform_float('color',rgb(col))
            stroke(tuple(points),unit).draw(pen)
        blended(draw)
    def dot(x,y,r,col):stamp(x,y,r*2,r*2,r,col)
    result=Pen(unit,0,stamp,None,line,dot)
    def txt(x,y,text,col,size=13,limit=0,*,literal=False):
        result.large(x,y,text if literal else language.native(text),col,11,limit)
    result.txt=txt
    result.ink=ink
    return result

def tool_icon(ui,key,x,y,ink,back):
    if key=='shot':
        ui.stamp(x,y-.8,18,12.5,2.2,ink)
        ui.stamp(x,y+5.7,8,4,1,ink)
        ui.dot(x,y-.8,4.2,back)
        ui.dot(x,y-.8,2.5,ink)
    elif key=='gallery':
        for d in (-1,0,1):ui.stamp(x-7.5,y+5.2*d,3.4,3.4,.5,ink)
        ui.stamp(x+2.6,y,12.6,13.8,1,ink)
        ui.stamp(x+2.6,y+.6,9.4,9,.5,back)
        ui.line([(x-1.4,y-3),(x+1.4,y+1),(x+3,y-1.2),(x+4.6,y+1.4),(x+6.6,y-3)],ink,1.5)
    elif key=='export':
        ui.line([(x,y+8),(x,y-2.5)],ink,1.9)
        ui.line([(x-4.4,y+1.6),(x,y-2.8),(x+4.4,y+1.6)],ink,1.9)
        ui.line([(x-7.5,y-3),(x-7.5,y-7.5),(x+7.5,y-7.5),(x+7.5,y-3)],ink,1.9)
    else:
        for i in range(8):
            a=i*math.tau/8
            ui.line([(x+5*math.cos(a),y+5*math.sin(a)),(x+8.4*math.cos(a),y+8.4*math.sin(a))],ink,3)
        ui.dot(x,y,6.2,ink)
        ui.dot(x,y,2.7,back)


# ---- the search bar

class Bar:
    # The search popup of Blender: rows of 20, ten of them, 12 above and below for the arrows.
    ROW=20
    MORE=12
    HEAD=34
    QUICK=36
    WIDE=296      # Grows with the effects on the number keys
    def __init__(self,ctx,area,objects):
        self.names=[o.name for o in objects]
        self.area=area
        self.search=''
        self.search_cursor=self.search_anchor=0
        self.search_selecting=False
        self.scroll=self.index=0
        self.count=1
        self.rect=0,0,0,0
        self.hits=[]
        self.tip=''
        self.exporting=False
        self.pointer=None
        self.options=settings(ctx)
        self.recent=effects.recent(ctx)
        self.find(ctx)
    def begin_search(self):self.search_anchor,self.search_cursor=0,len(self.search)
    def objects(self,ctx):return [o for n in self.names if (o:=ctx.view_layer.objects.get(n))]

    def find(self,ctx):
        """Effects for the selected layers. With nothing selected, every effect can be looked up."""
        self.hits=[]  # Discard the previous rows before the next redraw.
        self.results=[]
        if self.search.strip():
            hidden=self.options['hidden']
            self.results=[e for e in effects.search(self.objects(ctx),self.search,self.recent) if e.key not in hidden]
        self.index=self.scroll=0
        self.exporting=False

    def paint(self,view,x,y,W,H,unit,font,stamp,txt,line,dot):
        """Drawn as a menu of the timeline."""
        self.draw(Pen(unit,font,stamp,txt,line,dot),x-24,y+self.HEAD/2,W,H,getattr(view,'mouse',(-1,-1)))

    def lines(self,ui,W):
        """The number keys with their effects, over more lines when the window is narrow: [(key, name, width)]"""
        out=[[]]
        for key in sorted(self.options['quick']):
            e=entry(self.options['quick'][key])
            if not e:continue
            name=caption(e)
            wide=max(42,ui.measure(name)+20)
            if out[-1] and sum(r[2] for r in out[-1])+wide>W-12:out.append([])
            out[-1].append((key,name,wide))
        return out

    def draw(self,ui,x,y,W,H,mouse):
        mx,my=mouse
        self.hits=[]
        lines=self.lines(ui,W)
        w=min(W-10,max(self.WIDE,*(sum(r[2] for r in line)+2 for line in lines)))
        x=max(5,min(x,W-w-5))
        # The top stays where it is while results come and go.
        rows=max(1,min(10,int((H-self.HEAD-2*self.MORE-10)/self.ROW)))
        top=max(min(y,H-6),min(H-6,self.HEAD+rows*self.ROW+2*self.MORE+5))
        typed=bool(self.search.strip()) and not self.exporting
        n=self.count=max(1,min(rows,len(self.results)))
        self.pad=self.MORE if len(self.results)>n else 5
        foot=n*self.ROW+2*self.pad if typed else self.QUICK if self.exporting else self.QUICK*len(lines)
        h=self.HEAD+foot
        self.rect=x,top-h,w,h
        # No shadow. Nothing outside the frame may change.
        ui.stamp(x+w/2,top-h/2,w,h,toolbox.corner(),'win_bg',1/ui.unit,'win_edge')
        def hot(a,b,c,d,*what):
            self.hits.append((a,b,c,d,what))
            return a<=mx<a+c and b<=my<b+d
        cy=top-self.HEAD/2
        self.tip=''
        right=x+w-5-len(TOOLS)*27
        for i,(key,note) in enumerate(TOOLS):
            lit=hot(right+i*27,cy-13,26,26,'tool',key)
            on=key=='export' and self.exporting
            if lit or on:ui.rounded(right+i*27,cy-13,26,26,'win_choice' if on else 'win_button',4)
            if lit:self.tip=note
            lit=lit or on
            tool_icon(ui,key,right+i*27+13,cy,'win_active' if lit else 'win_text','win_choice' if on else 'win_button' if lit else 'win_bg')
        field=right-x-10
        ui.stamp(x+6+field/2,cy,field,22,4,'find',1/ui.unit,'find_edge')
        icons.draw(ui,'VIEWZOOM',x+18,cy,16,ui.ink('win_text'))
        left=x+31
        room=x+6+field-left-5
        start=0
        if self.search:
            while start<self.search_cursor and ui.measure(self.search[start:self.search_cursor])>room-2:start+=1
            a,b=(max(start,v) for v in sorted((self.search_anchor,self.search_cursor)))
            if b>a:
                p=ui.measure(self.search[start:a])
                ui.box(left+p,cy-8,min(room,ui.measure(self.search[start:b]))-p,16,'win_choice')
            ui.txt(left,cy-4.5,self.search[start:],'win_active',13,room,literal=True)
        else:ui.txt(left+4,cy-4.5,self.tip or '效果','win_muted',13,room-4)
        ui.box(left+ui.measure(self.search[start:self.search_cursor]),cy-8,1.4,16,'caret')
        base=top-self.HEAD
        if not typed:ui.box(x+1,base,w-2,1/ui.unit,'win_rule')
        if self.exporting:
            half=w/2
            for i,(key,label) in enumerate((('save','保存当前画面为 PNG…'),('copy','复制当前画面'))):
                at=x+i*half
                if hot(at,base-foot,half,foot,'export',key):ui.rounded(at+3,base-foot+3,half-6,foot-6,'win_button',4)
                ui.centered(at+half/2,base-foot/2,label,'win_link')
            ui.box(x+half,base-foot+1,1/ui.unit,foot-1,'win_rule')
            return
        if typed:
            self.draw_results(ui,x,base,w)
            return
        if not lines[0]:ui.txt(x+12,base-22,'在设置里给数字键 1–9 选常用效果','win_muted',13,w-20)
        for k,line in enumerate(lines):
            at=x+1
            low=base-(k+1)*self.QUICK
            # A full line shares what is left over. A short one stays on the left.
            extra=max(0,w-2-sum(r[2] for r in line))/len(line) if len(line)>3 and not k else 0
            for key,name,wide in line:
                wide+=extra
                lit=hot(at,low,wide,self.QUICK,'quick',key)
                if lit:ui.rounded(at+2,low+3,wide-4,self.QUICK-6,'win_button',4)
                ui.txt(at+(wide-ui.measure(name))/2,low+20,name,'win_link',13,literal=True)
                ui.txt(at+(wide-ui.measure(key))/2,low+6.5,key,'win_active' if lit else 'win_muted',12,literal=True)
                at+=wide
                if at<x+w-3:ui.box(at,low+1,1/ui.unit,self.QUICK-1,'win_rule')
            if k:ui.box(x+1,low+self.QUICK,w-2,1/ui.unit,'win_rule')

    def draw_results(self,ui,x,base,w):
        """Rows as in Blender's own search: the category, a small arrow, the icon and the name."""
        n=self.count
        self.scroll=max(0,min(self.scroll,max(0,len(self.results)-n)))
        for k,e in enumerate(self.results[self.scroll:self.scroll+n],self.scroll):
            low=base-self.pad-(k-self.scroll+1)*self.ROW
            on=k==self.index
            self.hits.append((x+6,low,w-12,self.ROW,('row',k)))
            if on:ui.rounded(x+6,low,w-12,self.ROW,'menu_hover',3)
            baseline=low+self.ROW/2-4.5
            at=x+11
            path=effect_menu.category(e)+' \u25b8 '
            ui.txt(at,baseline,path,'menu_muted',13,literal=True)
            at+=ui.measure(path)+5
            if icons.draw(ui,effect_menu.icon(e),at+10,low+self.ROW/2,16,ui.ink('menu_active' if on else 'menu_text')):at+=24
            name,other=effect_menu.names(e)
            ui.txt(at,baseline,name,'menu_active' if on else 'menu_text',13,x+w-12-at,literal=True)
            at+=ui.measure(name)+14
            size=ui.measure(other)
            if name!=other and at+size<x+w-12:ui.txt(x+w-12-size,baseline,other,'menu_dim',12,literal=True)
        if not self.results:ui.txt(x+11,base-self.pad-14.5,'没有找到，换个词试试','win_muted',13,w-24)
        for more,sign,low in ((self.scroll,'\u25b2',base-10),(self.scroll+n<len(self.results),'\u25bc',base-self.pad-n*self.ROW-10)):
            if more:ui.txt(x+(w-ui.measure(sign))/2,low,sign,'menu_text',13,literal=True)

    def event(self,view,ctx,e,x,y):
        """view is the timeline, or the host of a bar in the 3D view."""
        from . import PM_View
        k=e.type
        a,b,w,h=self.rect
        hit=next((v for i,j,ww,hh,v in reversed(self.hits) if i<=x<i+ww and j<=y<j+hh),None)
        if k=='WINDOW_DEACTIVATE':
            view.popup=None
            return
        if k=='MOUSEMOVE':
            # Rows that appear under a resting pointer do not take the choice away from the first one.
            spot=round(x),round(y)
            if hit and hit[0]=='row' and self.pointer not in (None,spot):self.index=hit[1]
            self.pointer=spot
            return
        if k in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
            self.scroll+=-2 if k=='WHEELUPMOUSE' else 2
            return
        if e.value not in ('PRESS','DOUBLE_CLICK'):return
        if k=='ESC' or k=='SPACE' and e.ctrl or pressed(ctx,e):
            view.popup=None
            return
        if k=='RIGHTMOUSE':
            if hit and hit[0]=='row':self.menu(ctx,self.results[hit[1]].key)
            elif hit and hit[0]=='quick':self.menu(ctx,self.options['quick'][hit[1]],hit[1])
            else:view.popup=None
            return
        if k=='LEFTMOUSE':
            if hit and hit[0]=='row':
                self.index=hit[1]
                self.choose(view,ctx)
            elif hit and hit[0]=='quick':self.use(view,ctx,self.options['quick'][hit[1]])
            elif hit==('tool','export'):self.exporting=not self.exporting
            elif hit and hit[0]=='export':
                view.popup=None
                if hit[1]=='save':bpy.ops.pm.search_file('INVOKE_DEFAULT',mode='PICTURE')
                else:bpy.ops.pm.picture_copy()
            elif hit and hit[0]=='tool':
                view.popup=None
                self.tool(view,ctx,hit[1])
            elif not (a<=x<a+w and b<=y<b+h):view.popup=None
            return
        if not self.search and k in DIGITS and not (e.ctrl or e.alt or e.oskey or e.shift):
            key=self.options['quick'].get(DIGITS[k])
            if key:self.use(view,ctx,key)
            return
        if k in ('DOWN_ARROW','UP_ARROW','TAB','PAGE_DOWN','PAGE_UP'):
            step={'DOWN_ARROW':1,'UP_ARROW':-1,'TAB':-1 if e.shift else 1,'PAGE_DOWN':self.count,'PAGE_UP':-self.count}[k]
            if self.results:
                at=self.index+step
                self.index=at%len(self.results) if abs(step)==1 else max(0,min(len(self.results)-1,at))
                self.scroll=max(self.index-self.count+1,min(self.index,self.scroll))
            return
        if k in ('RET','NUMPAD_ENTER'):
            self.choose(view,ctx)
            return
        if not k.endswith('MOUSE') and not k.startswith('TIMER'):
            before=self.search
            # Layer search owns the Unicode, selection and clipboard rules.
            PM_View.search_input(self,ctx,e,x,y,True)
            if self.search!=before:self.find(ctx)

    def choose(self,view,ctx):
        if self.results:self.use(view,ctx,self.results[self.index].key)

    def use(self,view,ctx,key):
        view.popup=None
        e=entry(key)
        objects=self.objects(ctx)
        if not e:view.say('节点组已改变，请重新搜索')
        elif not objects:view.say('请先选择图层')
        else:effects.apply(view if hasattr(view,'filt') else timeline(ctx),ctx,objects,e,view.say)

    def tool(self,view,ctx,key):
        if key=='settings':bpy.ops.pm.search_settings('INVOKE_DEFAULT')
        elif key=='gallery':open_gallery(view,ctx)
        else:shoot(ctx)

    def menu(self,ctx,key,slot=''):
        """Give the effect a number key, or stop listing it."""
        e=entry(key)
        def draw(menu,context):
            layout=menu.layout
            layout.operator_context='EXEC_DEFAULT'
            quick=settings(context)['quick']
            for n in range(1,10):
                now=entry(quick.get(str(n)))
                text=language.native('数字键')+f' {n}'+(f'    {caption(now)}' if now else '')
                layout.operator('pm.search_set',text=text,translate=False,icon='CHECKMARK' if quick.get(str(n))==key else 'BLANK1').cmd=json.dumps(['quick',str(n),key])
            layout.separator()
            if slot:layout.operator('pm.search_set',text=language.native('从数字键移除'),translate=False,icon='X').cmd=json.dumps(['quick',slot,''])
            else:layout.operator('pm.search_set',text=language.native('隐藏这个效果'),translate=False,icon='HIDE_ON').cmd=json.dumps(['hide',key])
        if e:ctx.window_manager.popup_menu(draw,title=caption(e))

    def refresh(self,ctx):
        self.options=settings(ctx)
        index=self.index
        self.find(ctx)
        self.index=max(0,min(index,len(self.results)-1))


def timeline(ctx):
    """The running timeline when it shows this scene."""
    from . import runner
    return runner if runner and runner.win==ctx.window and runner.scene_id==ctx.scene.session_uid else None

def searching(view):
    """The Effects menu or the quick bar is open. The Effects button lights up."""
    return view.menu_open or bool(view.popup and isinstance(view.popup[1],Bar))

def usable(objects):return [o for o in objects if o.is_editable and not o.pm_lock]

def begin(view,ctx):
    """The quick bar, at the pointer."""
    view.popup=('bright',Bar(ctx,view.area,effect_menu.targets(view,ctx)),*getattr(view,'mouse',(30,view.H-10)))
    view.pop_hits=[]
    view.set_divider_cursor(False)
    view.area.tag_redraw()


class PM_OT_search(bpy.types.Operator):
    bl_idname='pm.search'
    bl_label='PotatoKey · 搜索效果'
    bl_options={'INTERNAL'}
    @classmethod
    def poll(cls,ctx):return bool(ctx.area and ctx.area.type=='VIEW_3D' and ctx.region and ctx.region.type=='WINDOW')

    def invoke(self,ctx,event):
        self.area,self.region=ctx.area,ctx.region
        self.mouse=self.place(event)
        self.at=self.mouse
        self.popup=Bar(ctx,ctx.area,usable(ctx.selected_objects or ([ctx.object] if ctx.object else [])))
        self.handle=bpy.types.SpaceView3D.draw_handler_add(self.draw_bar,(),'WINDOW','POST_PIXEL')
        bars.add(self)
        ctx.window_manager.modal_handler_add(self)
        ctx.area.tag_redraw()
        return {'RUNNING_MODAL'}

    unit=1.
    def place(self,e):return (e.mouse_x-self.region.x)/self.unit,(e.mouse_y-self.region.y)/self.unit
    def say(self,text):self.report({'INFO'},language.native(text))

    def draw_bar(self):
        ctx=bpy.context
        if ctx.region!=self.region or not self.popup:return
        ui=canvas(ctx,self.region)
        if self.unit!=ui.unit:
            self.at=self.at[0]*self.unit/ui.unit,self.at[1]*self.unit/ui.unit
            self.mouse=self.mouse[0]*self.unit/ui.unit,self.mouse[1]*self.unit/ui.unit
            self.unit=ui.unit
        self.popup.draw(ui,self.at[0]-24,self.at[1]+21,self.region.width/ui.unit,self.region.height/ui.unit,self.mouse)

    def modal(self,ctx,e):
        if not self.handle:return {'FINISHED'}
        if self.area not in list(ctx.screen.areas) or self.area.type!='VIEW_3D':
            self.close()
            return {'CANCELLED'}
        if e.type.startswith('TIMER'):return {'PASS_THROUGH'}
        try:
            self.mouse=self.place(e)
            self.popup.event(self,ctx,e,*self.mouse)
        except Exception:
            self.close()
            raise
        if self.popup:
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}
        self.close()
        return {'FINISHED'}

    def cancel(self,ctx):self.close()

    def close(self):
        if self.handle:bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
        self.handle=None
        self.popup=None
        bars.discard(self)
        try:self.area.tag_redraw()
        except ReferenceError:pass


class PM_OT_search_set(bpy.types.Operator):
    bl_idname='pm.search_set'
    bl_label='PotatoKey'
    bl_description='改这一项'
    bl_options={'INTERNAL'}
    cmd:bpy.props.StringProperty(options={'SKIP_SAVE'})
    def execute(self,ctx):
        from . import runner
        op,*rest=json.loads(self.cmd)
        now=settings(ctx)
        if op=='quick':
            slot,key=rest
            quick={k:v for k,v in now['quick'].items() if v!=key and k!=slot}
            if key:quick[slot]=key
            store(ctx,quick=quick)
        elif op=='hide':store(ctx,hidden=[*now['hidden'],rest[0]])
        elif op=='show':store(ctx,hidden=[k for k in now['hidden'] if k!=rest[0]])
        elif op=='reset':
            store(ctx,quick=dict(QUICK),hidden=[],folder='')
            item=shortcut(ctx)
            if item:
                item.type,item.shift,item.ctrl,item.alt,item.oskey,item.active='SPACE',True,False,False,False,True
        popups=[b.popup for b in bars]+([runner.popup[1]] if runner and runner.popup and runner.popup[0]=='bright' else [])
        for bar in popups:
            if isinstance(bar,Bar):bar.refresh(ctx)
        return {'FINISHED'}


def _names(self,ctx,text):
    found=effects.search(None,text) if text.strip() else effects.table()
    return [caption(e) for e in found]

def _slot(n):
    def read(self):
        e=entry(settings(bpy.context)['quick'].get(str(n)))
        return caption(e) if e else ''
    def write(self,value):
        e=next((e for e in (*effects.table(),*effects.own_groups()) if value in (e.zh,e.en)),None)
        if value and not e:return
        quick={k:v for k,v in settings(bpy.context)['quick'].items() if k!=str(n) and not (e and v==e.key)}
        if e:quick[str(n)]=e.key
        store(bpy.context,quick=quick)
    return bpy.props.StringProperty(name='',get=read,set=write,search=_names,search_options={'SORT'},options={'SKIP_SAVE'})

class PM_OT_search_settings(bpy.types.Operator):
    bl_idname='pm.search_settings'
    bl_label='PotatoKey · 效果搜索设置'
    bl_options={'INTERNAL'}
    __annotations__={f'slot{n}':_slot(n) for n in range(1,10)}

    def invoke(self,ctx,event):return ctx.window_manager.invoke_popup(self,width=470)
    def execute(self,ctx):return {'FINISHED'}
    def draw(self,ctx):
        native=language.native
        now=settings(ctx)
        layout=self.layout
        layout.label(text=native('效果搜索设置'),translate=False)
        split=layout.split(factor=.5)
        left,right=split.column(),split.column()
        def row(label):
            pair=left.split(factor=.42)
            pair.label(text=native(label),translate=False)
            return pair.row(align=True)
        item=shortcut(ctx)
        cell=row('快捷键')
        if item:cell.prop(item,'type',text='',full_event=True)
        row('快照位置').operator('pm.search_file',text=Path(folder(ctx)).name,translate=False,icon='FILE_FOLDER').mode='FOLDER'
        cell=row('备份设置')
        cell.operator('pm.search_file',text=native('导出'),translate=False).mode='EXPORT'
        cell.operator('pm.search_file',text=native('导入'),translate=False).mode='IMPORT'
        left.operator('pm.search_set',text=native('恢复默认'),translate=False,icon='LOOP_BACK').cmd=json.dumps(['reset'])
        right.label(text=native('数字键 1–9'),translate=False)
        slots=right.column(align=True)
        for n in range(1,10):
            pair=slots.split(factor=.1,align=True)
            pair.label(text=str(n),translate=False)
            pair.prop(self,f'slot{n}',text='')
        if now['hidden']:
            layout.separator()
            layout.label(text=native('隐藏的效果，点一下恢复'),translate=False)
            grid=layout.grid_flow(columns=4,even_columns=True,align=True)
            for key in now['hidden']:
                e=entry(key)
                grid.operator('pm.search_set',text=caption(e) if e else key,translate=False,icon='HIDE_OFF').cmd=json.dumps(['show',key])


class PM_OT_search_file(bpy.types.Operator):
    bl_idname='pm.search_file'
    bl_label='PotatoKey'
    bl_description='选择文件或文件夹'
    bl_options={'INTERNAL'}
    mode:bpy.props.EnumProperty(items=[(k,k,'') for k in ('FOLDER','EXPORT','IMPORT','PICTURE')],options={'HIDDEN','SKIP_SAVE'})
    source:bpy.props.StringProperty(options={'HIDDEN','SKIP_SAVE'})
    filepath:bpy.props.StringProperty(subtype='FILE_PATH',options={'SKIP_SAVE'})
    directory:bpy.props.StringProperty(subtype='DIR_PATH',options={'SKIP_SAVE'})
    filter_glob:bpy.props.StringProperty(options={'HIDDEN','SKIP_SAVE'})
    check_existing:bpy.props.BoolProperty(default=True,options={'HIDDEN','SKIP_SAVE'})
    def invoke(self,ctx,event):
        base=folder(ctx)
        self.directory=str(base if base.is_dir() else base.parent if base.parent.is_dir() else Path.home())
        if self.mode=='PICTURE':
            self.filter_glob='*.png'
            self.filepath=str(Path(self.directory)/(Path(self.source).name if self.source else filename(ctx)))
        elif self.mode!='FOLDER':
            self.filter_glob='*.json'
            self.check_existing=self.mode=='EXPORT'
            self.filepath=str(Path(self.directory)/'PotatoKey.json')
        ctx.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}
    def execute(self,ctx):
        try:
            if self.mode=='FOLDER':store(ctx,folder=self.directory)
            elif self.mode=='EXPORT':
                Path(self.filepath).with_suffix('.json').write_text(json.dumps(settings(ctx),ensure_ascii=False,indent=1),'utf8')
            elif self.mode=='IMPORT':
                data=json.loads(Path(self.filepath).read_text('utf8'))
                if not isinstance(data,dict) or not isinstance(data.get('quick'),dict):raise ValueError('这不是效果搜索的设置文件')
                store(ctx,**{k:data[k] for k in ('quick','hidden','folder') if k in data})
            else:
                target=Path(self.filepath).with_suffix('.png')
                write_png(target,read_png(self.source) if self.source else capture(ctx,True))
        except (OSError,ValueError,RuntimeError) as exc:
            self.report({'WARNING'},language.native(str(exc)))
            return {'CANCELLED'}
        return {'FINISHED'}


class PM_OT_picture_copy(bpy.types.Operator):
    bl_idname='pm.picture_copy'
    bl_label='PotatoKey'
    bl_description='复制到剪贴板'
    bl_options={'INTERNAL'}
    source:bpy.props.StringProperty(options={'HIDDEN','SKIP_SAVE'})
    def execute(self,ctx):
        image=None
        path=self.source
        try:
            if not path:
                path=os.path.join(tempfile.gettempdir(),'potatokey_picture.png')
                write_png(path,capture(ctx,True))
            image=bpy.data.images.load(path,check_existing=False)
            with ctx.temp_override(edit_image=image):bpy.ops.image.clipboard_copy()
        except (OSError,ValueError,RuntimeError) as exc:
            self.report({'WARNING'},language.native(str(exc)))
            return {'CANCELLED'}
        finally:
            if image:bpy.data.images.remove(image)
            if not self.source:Path(path).unlink(missing_ok=True)
        notify(ctx,'画面已复制')
        return {'FINISHED'}


# ---- pictures

def viewport(ctx):
    """The 3D view under the pointer, or the largest one."""
    if ctx.area and ctx.area.type=='VIEW_3D':return ctx.area
    areas=[a for a in ctx.screen.areas if a.type=='VIEW_3D']
    return max(areas,key=lambda a:a.width*a.height,default=None)

def capture(ctx,full=False,width=1280):
    """The shot as the 3D view shows it, without overlays. RGB rows from the bottom up."""
    area=viewport(ctx)
    if not area:raise ValueError('请先打开一个三维视图')
    space=area.spaces.active
    region=next(r for r in area.regions if r.type=='WINDOW')
    scene=ctx.scene
    camera=scene.camera
    render=scene.render
    w,h=render.resolution_x*render.pixel_aspect_x,render.resolution_y*render.pixel_aspect_y
    if not camera:w,h=region.width,region.height
    elif full:w,h=w*render.resolution_percentage/100,h*render.resolution_percentage/100
    k=1. if full and camera else min(1.,width/w)
    k=min(k,8192/max(w,h))
    w,h=max(8,round(w*k)),max(8,round(h*k))
    graph=ctx.evaluated_depsgraph_get()
    if camera:
        ev=camera.evaluated_get(graph)
        view=ev.matrix_world.normalized().inverted()
        projection=ev.calc_matrix_camera(graph,x=w,y=h,scale_x=render.pixel_aspect_x,scale_y=render.pixel_aspect_y)
    else:view,projection=space.region_3d.view_matrix.copy(),space.region_3d.window_matrix.copy()
    overlay,shading=space.overlay.show_overlays,space.shading.type
    buffer=gpu.types.GPUOffScreen(w,h,format='RGBA8')
    try:
        space.overlay.show_overlays=False
        # Cycles cannot draw into an offscreen buffer.
        if shading=='RENDERED' and render.engine=='CYCLES':space.shading.type='MATERIAL'
        with buffer.bind():
            fb=gpu.state.active_framebuffer_get()
            fb.clear(color=(0.,0.,0.,1.))
            buffer.draw_view3d(scene,ctx.view_layer,space,region,view,projection,do_color_management=True,draw_background=True)
            data=fb.read_color(0,0,w,h,4,0,'UBYTE')
        data.dimensions=w*h*4
        return np.array(data,dtype=np.uint8).reshape(h,w,4)[:,:,:3].copy()
    finally:
        buffer.free()
        if space.shading.type!=shading:space.shading.type=shading
        space.overlay.show_overlays=overlay

def folder(ctx):
    chosen=settings(ctx)['folder']
    if chosen:return Path(bpy.path.abspath(chosen))
    pictures=Path.home()/'Pictures'
    return (pictures if pictures.is_dir() else Path.home())/'PotatoKey'

def filename(ctx):
    names=(Path(bpy.data.filepath).stem or 'untitled',ctx.scene.name,f'{ctx.scene.frame_current:05d}',time.strftime('%Y%m%d-%H%M%S'))
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+','_','_'.join(names))+'.png'

def pool():
    global worker
    if not worker:worker=ThreadPoolExecutor(1,'PotatoKey')
    return worker

def camera_frame(ctx,space,region):
    """Where the camera's picture is in a 3D view, in pixels, or None outside the camera."""
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    eye=space.region_3d
    camera=space.camera if space.use_local_camera else ctx.scene.camera
    if eye.view_perspective!='CAMERA' or not camera or camera.type!='CAMERA':return None
    matrix=camera.matrix_world.normalized()
    points=[location_3d_to_region_2d(region,eye,matrix@v) for v in camera.data.view_frame(scene=ctx.scene)]
    if None in points:return None
    box=min(p.x for p in points),min(p.y for p in points),max(p.x for p in points),max(p.y for p in points)
    return box if box[2]-box[0]>8 and box[3]-box[1]>8 else None

def shoot(ctx):
    """Take a snapshot once the search bar is off the screen. Saving goes on in the background."""
    global pending
    area=viewport(ctx)
    if pending:return
    if not area:
        notify(ctx,'请先打开一个三维视图')
        return
    # The message about the last one must not end up in this one.
    quiet()
    scene=ctx.scene
    pending=SimpleNamespace(area=area,window=ctx.window,frame=scene.frame_current,scene=scene.name,job=None)
    area.tag_redraw()
    bpy.app.timers.register(develop,first_interval=.06)

def develop():
    """Timer: copy the screen, then wait for the file."""
    global pending
    shot=pending
    if not shot:return None
    ctx=bpy.context
    try:
        if not shot.job:
            window,area=shot.window,shot.area
            space=area.spaces.active
            region=next(r for r in area.regions if r.type=='WINDOW')
            base=folder(ctx)
            base.mkdir(parents=True,exist_ok=True)
            path=base/filename(ctx)
            n=2
            while path.exists():
                path=base/f'{path.stem.split(" ~")[0]} ~{n}.png'
                n+=1
            with ctx.temp_override(window=window,area=area,region=region):box=camera_frame(ctx,space,region)
            a,b,c,d=box or (0,0,region.width,region.height)
            rect=[max(0,math.ceil(a)),max(0,math.ceil(b)),min(region.width,math.floor(c)),min(region.height,math.floor(d))]
            if rect[2]-rect[0]<8 or rect[3]-rect[1]<8:rect,box=[0,0,region.width,region.height],None
            part=[(rect[0]-a)/(c-a),(rect[1]-b)/(d-b),(rect[2]-a)/(c-a),(rect[3]-b)/(d-b)] if box else None
            note=dict(frame=shot.frame,scene=shot.scene,file=origin(),session=session,part=part)
            rect=[rect[0]+region.x,rect[1]+region.y,rect[2]+region.x,rect[3]+region.y]
            handle=grab.window(window.width,window.height) if grab.available() else None
            shot.job=pool().submit(keep,handle,(window.width,window.height),rect,path,note)
            shot.path,shot.note=path,note
            return .02
        if not shot.job.done():return .02
        if not shot.job.result():
            # The screen could not be read here: draw the view once instead.
            with ctx.temp_override(window=shot.window,area=shot.area):rows=capture(ctx)
            shot.note['part']=[0,0,1,1] if ctx.scene.camera else None
            shot.job=pool().submit(save,shot.path,rows,shot.note)
            return .02
        pending=None
        notify(ctx,f'Snapshot of frame {shot.frame}' if language.current(ctx)=='EN' else f'已拍快照：第 {shot.frame} 帧')
        if gallery:gallery.show(shot.path)
    except (OSError,ValueError,RuntimeError,ReferenceError,StopIteration) as exc:
        pending=None
        notify(ctx,str(exc) or '请先打开一个三维视图')
    return None

def keep(handle,size,rect,path,note):
    """In the background: copy the screen and save it."""
    rows=grab.pixels(handle,*size,rect) if handle else None
    return rows is not None and save(path,rows,note)

def save(path,rows,note):
    write_png(path,rows,note)
    return True

_note=None
def notify(ctx,text):
    """A short message at the bottom of the 3D view."""
    global _note
    quiet()
    area=viewport(ctx)
    if not area:return
    region=next(r for r in area.regions if r.type=='WINDOW')
    text=language.native(text)
    def draw():
        if bpy.context.region!=region:return
        ui=canvas(bpy.context,region)
        w=ui.measure(text)+26
        x,y=region.width/ui.unit/2,34
        if gallery and gallery.area==area:y=gallery.rect[1]+gallery.rect[3]+22
        ui.stamp(x,y,w,26,4,'win_bg',1,'win_edge')
        ui.centered(x,y,text,'win_active')
    _note=area,bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_PIXEL')
    area.tag_redraw()
    bpy.app.timers.register(quiet,first_interval=1.6)

def quiet():
    global _note
    if _note:
        area,handle=_note
        _note=None
        bpy.types.SpaceView3D.draw_handler_remove(handle,'WINDOW')
        try:area.tag_redraw()
        except ReferenceError:pass
    if bpy.app.timers.is_registered(quiet):bpy.app.timers.unregister(quiet)

def write_png(path,rows,note=None):
    h,w=rows.shape[:2]
    def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    raw=np.zeros((h,1+w*3),np.uint8)
    raw[:,1:]=rows[::-1].reshape(h,w*3)
    body=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',w,h,8,2,0,0,0))
    if note:body+=chunk(b'tEXt',b'PotatoKey\0'+json.dumps(note).encode('ascii'))
    Path(path).write_bytes(body+chunk(b'IDAT',zlib.compress(raw.tobytes(),4))+chunk(b'IEND',b''))

def read_note(path):
    """What a snapshot says about itself, or None for any other picture."""
    try:
        with open(path,'rb') as f:head=f.read(8192)
        if head[37:41]!=b'tEXt':return None
        size,=struct.unpack('>I',head[33:37])
        kind,_,text=head[41:41+size].partition(b'\0')
        note=json.loads(text) if kind==b'PotatoKey' else None
        return note if isinstance(note,dict) and isinstance(note.get('frame'),int) else None
    except (OSError,ValueError,struct.error):return None

def read_png(path):
    data=Path(path).read_bytes()
    w,h=struct.unpack('>2I',data[16:24])
    pos,packed=8,b''
    while pos<len(data):
        size,kind=struct.unpack('>I4s',data[pos:pos+8])
        if kind==b'IDAT':packed+=data[pos+8:pos+8+size]
        pos+=12+size
    raw=np.frombuffer(zlib.decompress(packed),np.uint8).reshape(h,1+w*3)
    if raw[:,0].any():raise ValueError('这张快照被别的软件改过，读不出来')
    return raw[:,1:].reshape(h,w,3)[::-1]

def origin():
    """Tells files apart without writing a path into a picture."""
    return hashlib.sha256(bpy.data.filepath.encode('utf8')).hexdigest()[:16] if bpy.data.filepath else ''

def listing(ctx):
    rows=[]
    try:paths=sorted(folder(ctx).glob('*.png'),key=lambda p:p.stat().st_mtime)
    except OSError:return rows
    for p in paths[-400:]:
        note=read_note(p)
        if note and note.get('scene')==ctx.scene.name and (note.get('session')==session or origin() and note.get('file')==origin()):
            part=note.get('part',[0,0,1,1])
            rows.append((p,note['frame'],part if isinstance(part,list) and len(part)==4 else None))
    return rows

def texture(rows,most):
    """What the graphics card needs. Safe outside the main thread."""
    step=max(1,math.ceil(max(rows.shape[:2])/most))
    small=rows[::step,::step]
    h,w=small.shape[:2]
    data=np.ones((h,w,4),np.float32)
    data[:,:,:3]=small/np.float32(255)
    return (w,h),data.ravel(),rows.shape[1]/rows.shape[0]

def develop_picture(path,small):return texture(read_png(path),260 if small else 4096)

def picture(tex,x,y,w,h,unit,a=0.,b=1.):
    """Part a to b of a texture, in its own place."""
    if b<=a:return
    shader=gpu.shader.from_builtin('IMAGE')
    p,q=(x+w*a)*unit,(x+w*b)*unit
    batch=batch_for_shader(shader,'TRI_FAN',{'pos':[(p,y*unit),(q,y*unit),(q,(y+h)*unit),(p,(y+h)*unit)],'texCoord':[(a,0),(b,0),(b,1),(a,1)]})
    shader.bind()
    shader.uniform_sampler('image',tex)
    batch.draw(shader)


# ---- the snapshot window

def open_gallery(view,ctx):
    """In the 3D view, where the picture is. The rest of Blender stays usable."""
    if gallery:
        gallery.close()
        return
    area=viewport(ctx)
    if not area:
        view.say('请先打开一个三维视图')
        return
    with ctx.temp_override(area=area,region=next(r for r in area.regions if r.type=='WINDOW')):bpy.ops.pm.snapshots('INVOKE_DEFAULT')


class PM_OT_snapshots(bpy.types.Operator):
    bl_idname='pm.snapshots'
    bl_label='PotatoKey · 快照'
    bl_options={'INTERNAL'}
    @classmethod
    def poll(cls,ctx):return bool(ctx.area and ctx.area.type=='VIEW_3D')

    unit=1.
    def invoke(self,ctx,event):
        global gallery
        if gallery:gallery.close()
        self.area=ctx.area
        self.region=next(r for r in ctx.area.regions if r.type=='WINDOW')
        self.win=ctx.window
        self.mouse=-1,-1
        self.rect=self.wall=0,0,0,0
        self.room=0,0
        self.hits=[]
        self.off=[0,14]      # From the middle, and from the bottom
        self.wipe=.5
        self.drag=None
        self.over=self.pointer=False
        self.scroll=0
        self.columns=5
        self.gone=None
        self.textures={}     # (path, thumbnail or not): picture, or None when unreadable
        self.jobs={}
        self.load(ctx)
        self.picked=len(self.shots)-1
        self.scroll=9999
        self.handle=bpy.types.SpaceView3D.draw_handler_add(self.paint,(),'WINDOW','POST_PIXEL')
        self.timer=ctx.window_manager.event_timer_add(.1,window=ctx.window)
        gallery=self
        ctx.window_manager.modal_handler_add(self)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def load(self,ctx):
        self.shots=listing(ctx)
        self.place=(folder(ctx),bpy.data.filepath,ctx.scene.name)

    def show(self,path):
        self.load(bpy.context)
        self.picked=next((i for i,s in enumerate(self.shots) if s[0]==path),len(self.shots)-1)
        self.scroll=9999
        self.gone=None
        self.area.tag_redraw()

    def tex(self,path,small=False):
        """The picture, or None until it has been read."""
        key=path,small
        if key not in self.textures:
            if key not in self.jobs:self.jobs[key]=pool().submit(develop_picture,path,small)
            if not self.jobs[key].done():return None
            try:
                size,data,ratio=self.jobs[key].result()
                self.textures[key]=gpu.types.GPUTexture(size,format='RGBA8',data=gpu.types.Buffer('FLOAT',len(data),data)),ratio
            except (OSError,ValueError,RuntimeError,zlib.error,struct.error):self.textures[key]=None
            del self.jobs[key]
            # Only a few large pictures stay on the graphics card.
            for old in [k for k in self.textures if not k[1]][:-3]:del self.textures[old]
        return self.textures[key]

    # ---- drawing

    def paint(self):
        ctx=bpy.context
        if ctx.region!=self.region or not self.handle or pending and pending.area==self.area:return
        ui=canvas(ctx,self.region)
        self.unit=ui.unit
        native=language.native
        side=next((r for r in self.area.regions if r.type=='UI' and r.width>1),None)
        W=(side.x-self.region.x if side else self.region.width)/ui.unit
        H=self.region.height/ui.unit
        self.room=W,H
        self.hits=[]
        mx,my=self.mouse
        def hot(a,b,c,d,*what):
            self.hits.append((a,b,c,d,what))
            return a<=mx<a+c and b<=my<b+d and not self.drag
        shot=self.shots[self.picked] if 0<=self.picked<len(self.shots) else None
        # The snapshot lies over the view itself, left of the line. Right of it is the live view.
        tex=self.tex(shot[0]) if shot else None
        self.wall=0,0,0,0
        if tex:
            box=camera_frame(ctx,self.area.spaces.active,self.region) if shot[2] else None
            if box:
                a,b,c,d=box
                p=shot[2]
                box=a+(c-a)*p[0],b+(d-b)*p[1],(c-a)*(p[2]-p[0]),(d-b)*(p[3]-p[1])
            else:
                k=min(self.region.width/tex[1],self.region.height)
                box=(self.region.width-k*tex[1])/2,(self.region.height-k)/2,k*tex[1],k
            gx,gy,gw,gh=self.wall=[v/ui.unit for v in box]
            picture(tex[0],gx,gy,gw,gh,ui.unit,0,self.wipe)
            line=gx+gw*self.wipe
            low,high=max(0,gy),min(H,gy+gh)
            near=hot(line-8,low,16,high-low,'wipe') or self.drag and self.drag[0]=='wipe'
            ui.box(line-1.6,low,3.2,high-low,(0.,0.,0.,.4))
            ui.box(line-.8,low,1.6,high-low,'win_choice' if near else (1.,1.,1.,1.))
            head=sum(r.height for r in self.area.regions if r.type in ('HEADER','TOOL_HEADER') and r.height>1 and r.alignment!='BOTTOM')/ui.unit
            ty=min(high,H-head)-18
            for label,left in (('快照',True),('现在',False)):
                size=ui.measure(native(label))
                at=line-10-size if left else line+10
                ui.stamp(at+size/2,ty,size+12,18,3,(0.,0.,0.,.6))
                ui.txt(at,ty-4.5,label,(1.,1.,1.,1.),12)
        # The strip.
        pad,thumbs=11,64
        w=min(620,W-12)
        h=26+pad+thumbs+pad-2+24+pad+(24 if self.gone else 0)
        if w<250 or H<h+20:
            ui.txt(12,12,'把三维视图拉大一点，才放得下快照窗口','win_active',13)
            self.rect=0,0,0,0
            return
        x=max(4,min(W-w-4,(W-w)/2+self.off[0]))
        y=max(4,min(H-h-4,self.off[1]))
        self.rect=x,y,w,h
        self.hits.append((x,y,w,h,('strip',)))
        toolbox.surface(ui,x,y,w,h)
        top=y+h
        ui.stamp(x+w/2,top-13,w-2/ui.unit,25,3,'win_head')
        ui.box(x+1/ui.unit,top-26,w-2/ui.unit,4,'win_head')
        hot(x,top-26,w,26,'title')
        ui.txt(x+pad,top-17,'快照','win_text',13)
        lit=hot(x+w-27,top-24,22,22,'close')
        for d in (-1,1):ui.line([(x+w-20,top-13-4*d),(x+w-12,top-13+4*d)],'win_active' if lit else 'win_muted',1.4)
        ty=top-26-pad-thumbs
        self.columns=max(2,int((w-2*pad+7)/113))
        cell=(w-2*pad+7)/self.columns
        self.scroll=max(0,min(self.scroll,len(self.shots)-self.columns))
        if not self.shots:ui.centered(x+w/2,ty+thumbs/2,'还没有快照，点搜索条上的相机拍一张','win_muted')
        for i,(path,frame,_) in enumerate(self.shots[self.scroll:self.scroll+self.columns],self.scroll):
            cx=x+pad+(i-self.scroll)*cell
            size=cell-7
            on=i==self.picked
            lit=hot(cx,ty,size,thumbs,'pick',i)
            ui.stamp(cx+size/2,ty+thumbs/2,size,thumbs,3,'win_lift' if lit else 'win_well',1.6 if on else 0,'win_choice')
            small=self.tex(path,True)
            if small:
                th=thumbs-21
                tw=min(size-6,th*small[1])
                th=tw/small[1]
                picture(small[0],cx+(size-tw)/2,ty+18+(thumbs-21-th)/2,tw,th,ui.unit)
            label=f'第 {frame} 帧' if language.current(ctx)!='EN' else f'Frame {frame}'
            ui.txt(cx+(size-ui.measure(label))/2,ty+5,label,'win_active' if on or lit else 'win_muted',12,literal=True)
        if len(self.shots)>self.columns:
            full=w-2*pad
            thumb=full*self.columns/len(self.shots)
            ui.stamp(x+pad+thumb/2+(full-thumb)*self.scroll/(len(self.shots)-self.columns),ty-4,thumb,2,1,'win_muted')
        by=y+pad+(24 if self.gone else 0)
        at=x+pad
        for key,label in (('jump','跳到这一帧'),('copy','复制'),('save','存为 PNG…'),('drop','删除')):
            size=ui.measure(native(label))+22
            lit=bool(shot) and hot(at,by,size,24,key)
            ui.rounded(at,by,size,24,'win_hover' if lit else 'win_button',3)
            ui.centered(at+size/2,by+12,label,'win_active' if lit else 'win_text' if shot else 'win_muted')
            at+=size+6
        if shot and (shot[0],False) in self.textures and not tex:ui.txt(at+6,by+7.5,'这张快照被别的软件改过，读不出来','win_muted',12,x+w-pad-at)
        if self.gone:
            text=native('已删除')+f' {native("第")} {self.gone[2]} {native("帧")}'
            ui.txt(x+pad,y+pad+3,text,'win_muted',12,literal=True)
            bx=x+pad+ui.measure(text)+8
            size=ui.measure(native('撤销'))+20
            lit=hot(bx,y+pad-3,size,21,'back')
            ui.rounded(bx,y+pad-3,size,21,'win_hover' if lit else 'win_button',3)
            ui.centered(bx+size/2,y+pad+7.5,'撤销','win_active' if lit else 'win_text')

    # ---- input

    def modal(self,ctx,e):
        if not self.handle:return {'FINISHED'}
        if self.area not in list(ctx.screen.areas) or self.area.type!='VIEW_3D':
            self.close()
            return {'CANCELLED'}
        if e.type=='TIMER':
            self.follow(ctx)
            return {'PASS_THROUGH'}
        if ctx.window!=self.win or e.type.startswith('TIMER'):return {'PASS_THROUGH'}
        x,y=self.mouse=(e.mouse_x-self.region.x)/self.unit,(e.mouse_y-self.region.y)/self.unit
        if self.drag:
            kind,ox,oy,start=self.drag
            if e.type in ('MOUSEMOVE','LEFTMOUSE'):
                if kind=='title':self.off=[start[0]+x-ox,start[1]+y-oy]
                else:self.slide(x)
            if e.type in ('LEFTMOUSE','ESC') and e.value in ('RELEASE','PRESS') or e.type=='WINDOW_DEACTIVATE':self.drag=None
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}
        a,b,w,h=self.rect
        strip=a<=x<a+w and b<=y<b+h
        under={r.type for r in self.area.regions if r.width>1 and r.x<=e.mouse_x<r.x+r.width and r.y<=e.mouse_y<r.y+r.height}
        line=not strip and under=={'WINDOW'} and any(v==('wipe',) and i<=x<i+ww and j<=y<j+hh for i,j,ww,hh,v in self.hits)
        self.cursor(line)
        if not strip and not (line and e.type in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE','LEFTMOUSE')):
            if self.over:
                self.over=False
                self.area.tag_redraw()
            return {'PASS_THROUGH'}
        self.over=True
        self.area.tag_redraw()
        if e.type in ('MOUSEMOVE','INBETWEEN_MOUSEMOVE'):return {'PASS_THROUGH'}
        if e.type in ('WHEELUPMOUSE','WHEELDOWNMOUSE'):
            self.scroll+=-1 if e.type=='WHEELUPMOUSE' else 1
            return {'RUNNING_MODAL'}
        if e.value not in ('PRESS','DOUBLE_CLICK'):return {'RUNNING_MODAL'} if e.type.endswith('MOUSE') else {'PASS_THROUGH'}
        if e.type=='ESC':
            self.close()
            return {'FINISHED'}
        if e.type=='DEL':self.act(ctx,('drop',))
        elif e.type in ('LEFT_ARROW','RIGHT_ARROW') and self.shots:
            self.picked=max(0,min(len(self.shots)-1,self.picked+(1 if e.type=='RIGHT_ARROW' else -1)))
            self.scroll=max(self.picked-self.columns+1,min(self.picked,self.scroll))
        elif e.type=='LEFTMOUSE':
            hit=next((v for i,j,ww,hh,v in reversed(self.hits) if i<=x<i+ww and j<=y<j+hh),None)
            if hit and hit[0]=='title':self.drag='title',x,y,[a-(self.room[0]-w)/2,b]
            elif hit and hit[0]=='wipe':
                self.drag='wipe',x,y,self.wipe
                self.slide(x)
            elif hit:self.act(ctx,hit)
        elif not e.type.endswith('MOUSE'):return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'} if self.handle else {'FINISHED'}

    def slide(self,x):
        a,_,w,_=self.wall
        if w:self.wipe=max(0.,min(1.,(x-a)/w))

    def cursor(self,on):
        """A sideways arrow over the line."""
        if on==self.pointer:return
        self.pointer=on
        if on:self.win.cursor_modal_set('MOVE_X')
        else:self.win.cursor_modal_restore()

    def act(self,ctx,hit):
        op=hit[0]
        if op=='close':
            self.close()
            return
        if op=='pick':
            self.picked=hit[1]
            return
        if op=='back':
            path,kept,frame=self.gone
            try:
                shutil.move(kept,path)
                self.show(path)
            except OSError as exc:self.report({'WARNING'},str(exc))
            self.gone=None
            return
        if not 0<=self.picked<len(self.shots):return
        path,frame,_=self.shots[self.picked]
        if op=='jump':ctx.scene.frame_set(frame)
        elif op=='copy':bpy.ops.pm.picture_copy(source=str(path))
        elif op=='save':bpy.ops.pm.search_file('INVOKE_DEFAULT',mode='PICTURE',source=str(path))
        elif op=='drop':
            # Kept aside so it can come back until another one is deleted.
            kept=os.path.join(tempfile.gettempdir(),'potatokey_deleted_snapshot.png')
            try:
                Path(kept).unlink(missing_ok=True)
                shutil.move(path,kept)
            except OSError as exc:
                self.report({'WARNING'},str(exc))
                return
            self.gone=path,kept,frame
            index=self.picked
            self.load(ctx)
            self.picked=min(index,len(self.shots)-1)

    def follow(self,ctx):
        """Show pictures as they arrive, and the right ones after another file or scene was opened."""
        if any(j.done() for j in self.jobs.values()):self.area.tag_redraw()
        if self.drag:return
        if (folder(ctx),bpy.data.filepath,ctx.scene.name)!=self.place:
            self.load(ctx)
            self.picked=len(self.shots)-1
            self.area.tag_redraw()

    def cancel(self,ctx):self.close()

    def close(self):
        global gallery
        if not self.handle:return
        bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
        self.handle=None
        try:bpy.context.window_manager.event_timer_remove(self.timer)
        except (ReferenceError,RuntimeError,ValueError):pass
        self.cursor(False)
        self.textures.clear()
        self.jobs.clear()
        if gallery is self:gallery=None
        try:self.area.tag_redraw()
        except ReferenceError:pass


def busy():return bool(bars or gallery or pending)

def stop(new_file=False):
    global session,pending
    pending=None
    quiet()
    if new_file:session=uuid.uuid4().hex
    for b in list(bars):b.close()
    if gallery:gallery.close()


CLASSES=(PM_OT_search,PM_OT_search_set,PM_OT_search_settings,PM_OT_search_file,PM_OT_picture_copy,PM_OT_snapshots)
_keymap=None

def register():
    global _keymap
    for cls in CLASSES:bpy.utils.register_class(cls)
    config=bpy.context.window_manager.keyconfigs.addon
    if config:
        keymap=config.keymaps.new('Object Mode',space_type='EMPTY')
        _keymap=keymap,keymap.keymap_items.new('pm.search','SPACE','PRESS',shift=True)

def unregister():
    global _keymap,_gpu,worker
    stop()
    if bpy.app.timers.is_registered(develop):bpy.app.timers.unregister(develop)
    # Not waiting: copying the screen may itself wait for this thread.
    if worker:worker.shutdown(wait=False)
    worker=None
    if _keymap:
        try:_keymap[0].keymap_items.remove(_keymap[1])
        except (ReferenceError,RuntimeError):pass
    _keymap=_gpu=None
    for cls in reversed(CLASSES):bpy.utils.unregister_class(cls)
