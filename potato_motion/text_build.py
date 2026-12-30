"""The nodes behind text animation.

Everything that never changes lives in shared groups, made once per file, so
adding an animator only touches a short list of nodes in the layer's own group.
"""
import hashlib, math
import bpy
from .text_nodes import Graph,is_socket

VERSION=1                # Raise when any part below changes.
PART='_pm_text_part'

# Written on the letters, read by the materials. A mesh without them reads zero, which changes nothing.
FADE='pm_text_fade'                            # How much is missing.
TINT,SHARE,HSB='pm_text_tint','pm_text_share','pm_text_hsb'     # New color and its share; hue, saturation, brightness to add.
EDGE='pm_text_edge'                            # Finished outline color.
SLOT='pm_text_slot'
WIDTH='pm_text_width'
SEAT='pm_text_seat'

UNITS=('百分比','索引')
BASIS=('字符','不包含空格的字符','词','行')
MODES=('相加','相减','相交','最小值','最大值','差值')
SHAPES=('正方形','上斜坡','下斜坡','三角形','圆形','平滑')
TRACK=('之前和之后','之前','之后')
RANGE=('保留大小写及数字','完整的 Unicode')
CELL=('左侧','中心','右侧')
GROUPING=('字符','词','行','全部')
ORDER=('填充在描边之上','描边在填充之上')

UPPER=''.join(map(chr,range(65,91)))
LOWER=''.join(map(chr,range(97,123)))
DIGITS='0123456789'
MARKS='!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~'
PLAIN=UPPER+LOWER+DIGITS+MARKS+' '
KERN=7                   # Digits per letter in the kerning string.
REACH=40                 # Neighbours kept ready for characters outside ASCII.
CAP=.629                 # Height of the box Grouping Alignment is measured in.

PLACES=[('字符位置','Int'),('非空格位置','Int'),('词位置','Int'),('行位置','Int')]
TOTALS=[('字符总数','Int'),('非空格总数','Int'),('词总数','Int'),('行总数','Int')]


class Builder(Graph):
    """A graph that can use the shared parts."""
    def part(self,name,ins,outs,make,*values):
        n=self.node('GeometryNodeGroup')
        n.node_tree=part_tree(name,ins,outs,make)
        for s,v in zip(n.inputs,values):self.feed(s,v)
        out=[s for s in n.outputs if s.name]
        return out[0] if len(out)==1 else out
    def menu(self,socket,names):
        n=self.node('GeometryNodeMenuSwitch',data_type='INT')
        n.enum_items.clear()
        for name in names:n.enum_items.new(name)
        for k,s in enumerate(s for s in n.inputs if s.type=='INT'):s.default_value=k
        self.tree.links.new(socket,n.inputs[0])
        return n.outputs['Output']
    def bezier(self,*values):
        return self.part('贝塞尔缓动',[(k,'Float') for k in ('x','x1','y1','x2','y2')],[('y','Float')],ease,*values)
    def attribute(self,name,kind='FLOAT'):
        n=self.node('GeometryNodeInputNamedAttribute',data_type=kind)
        n.inputs['Name'].default_value=name
        return n.outputs[0]
    def color(self,r,g,b,a=1.,mode='RGB'):
        n=self.node('FunctionNodeCombineColor',mode=mode)
        for s,v in zip(n.inputs,(r,g,b,a)):self.feed(s,v)
        return n.outputs[0]
    def channels(self,color,mode='RGB'):
        n=self.node('FunctionNodeSeparateColor',mode=mode)
        self.feed(n.inputs[0],color)
        return tuple(n.outputs)[:3]
    def join(self,*parts):
        """The last one is drawn first."""
        n=self.node('GeometryNodeJoinGeometry')
        for p in parts:self.tree.links.new(p,n.inputs[0])
        return n.outputs[0]
    def tool(self,kind,values,**props):
        n=self.node(kind,**props)
        for k,v in values.items():self.feed(n.inputs[k],v)
        return n


def part_tree(name,ins,outs,make):
    full='PM · 文字 · '+name
    tree=next((t for t in bpy.data.node_groups if t.get(PART)==f'{name}/{VERSION}' and not t.library),None)
    if tree:return tree
    tree=bpy.data.node_groups.new(full,'GeometryNodeTree')
    tree[PART]=f'{name}/{VERSION}'
    for label,kind in ins:tree.interface.new_socket(label,in_out='INPUT',socket_type='NodeSocket'+kind)
    for label,kind in outs:tree.interface.new_socket(label,in_out='OUTPUT',socket_type='NodeSocket'+kind)
    g=Builder(tree)
    result=make(g,*[s for s in g.node('NodeGroupInput').outputs if s.bl_idname!='NodeSocketVirtual'])
    if not isinstance(result,(tuple,list)):result=(result,)
    end=g.node('NodeGroupOutput')
    for s,v in zip(end.inputs,result):g.feed(s,v)
    return tree


# ---- shared parts

def ease(g,x,x1,y1,x2,y2):
    """The y of a unit Bezier at a given x."""
    def poly(p1,p2):
        c=g.mul(p1,3.)
        b=g.sub(g.mul(g.sub(p2,p1),3.),c)
        return g.sub(g.sub(1.,c),b),b,c
    def value(k,u):
        a,b,c=k
        return g.mul(g.madd(g.madd(a,u,b),u,c),u)
    kx,ky=poly(x1,x2),poly(y1,y2)
    u,step=.5,.25
    for _ in range(14):
        u=g.madd(g.less(value(kx,u),x),2*step,g.sub(u,step))
        step/=2
    y=value(ky,u)
    y=g.switch(g.compare('LESS_EQUAL',x,0.,'FLOAT'),y,0.)
    return g.switch(g.compare('GREATER_EQUAL',x,1.,'FLOAT'),y,1.)


CHARS=[('点','Geometry'),('一行排开','Geometry'),('文字','String'),('行','Int'),('词','Int'),('字心','Vector')]
CHARS_OUT=[('点','Geometry'),('字','String'),('序号','Int'),('真字','Bool'),('有墨','Bool'),('行','Int'),('词','Int'),('x','Float'),('y','Float'),
           ('宽','Float'),('行首','Int'),('行尾','Int'),('换行数','Int'),*PLACES,*TOTALS]
def characters(g,instances,ruler,body,line,word,pivot):
    """What each character is and where it stands in the text."""
    points=g.tool('GeometryNodeInstancesToPoints',{'Instances':instances}).outputs[0]
    index=g.node('GeometryNodeInputIndex').outputs[0]
    letter=g.tool('FunctionNodeSliceString',{'String':body,'Position':index,'Length':1}).outputs[0]
    def equals(key):return g.tool('FunctionNodeMatchString',{'String':letter,'Key':key}).outputs[0]
    enter=equals(g.node('FunctionNodeInputSpecialCharacters').outputs[0])
    real=g.logic('NOT',enter)
    blank=g.logic('OR',g.logic('OR',equals(' '),equals('\u3000')),equals('\u00a0'))
    ink=g.logic('AND',real,g.logic('NOT',blank))
    at=g.node('GeometryNodeInputPosition').outputs[0]
    points,(real,ink,line,word,at,pivot,index)=g.hold(points,[('BOOLEAN',real),('BOOLEAN',ink),('INT',line),('INT',word),('VECTOR',at),('VECTOR',pivot),('INT',index)])
    before,_,total=g.running(real,kind='INT')
    inked,_,inks=g.running(ink,kind='INT')
    _,words=g.extent(g.switch(ink,0,word,'INT'),kind='INT')
    _,lines=g.extent(g.switch(real,0,line,'INT'),kind='INT')
    breaks=g.running(enter,kind='INT')[2]
    # The first and last character of each line, blank lines included.
    first,_=g.extent(index,line,'INT')
    _,last=g.extent(g.switch(real,-1,index,'INT'),line,'INT')
    last=g.integer('MAXIMUM',last,first)
    x,y,_=g.xyz(at)
    after=g.integer('ADD',index,1)
    same=g.logic('AND',g.compare('EQUAL',g.at(line,after,'INT'),line),g.compare('LESS_THAN',after,g.integer('ADD',total,breaks)))
    # The last character of a line has no neighbour to measure against, so ask a layout without line ends.
    ruler=g.tool('GeometryNodeInstancesToPoints',{'Instances':ruler}).outputs[0]
    spot=g.node('GeometryNodeInputPosition').outputs[0]
    def mark(k):return g.xyz(g.tool('GeometryNodeSampleIndex',{'Geometry':ruler,'Value':spot,'Index':k},data_type='FLOAT_VECTOR',domain='POINT').outputs[0])[0]
    wide=g.switch(real,0.,g.switch(same,g.sub(mark(after),mark(index)),g.sub(g.at(x,after),x)))
    points,out=g.hold(points,[('INT',before),('INT',inked),('INT',total),('INT',inks),('INT',words),('INT',lines),('INT',first),('INT',last),('FLOAT',wide),('INT',breaks)])
    before,inked,total,inks,words,lines,first,last,wide,breaks=out
    one=lambda v:g.integer('ADD',v,1)
    return points,letter,index,real,ink,line,word,x,y,wide,first,last,breaks,before,inked,word,line,total,inks,one(words),one(lines)


def shuffled(g,points,place,seed,when):
    """A random order of the units a selector counts."""
    index=g.node('GeometryNodeInputIndex').outputs[0]
    points,(home,)=g.hold(points,[('INT',index)])
    def sort(geometry,weight):return g.tool('GeometryNodeSortElements',{'Geometry':geometry,'Sort Weight':weight},domain='POINT').outputs[0]
    mixed=sort(points,g.random('FLOAT',place,seed))
    here=g.node('GeometryNodeInputIndex').outputs[0]
    other=g.compare('NOT_EQUAL',g.at(place,g.integer('SUBTRACT',here,1),'INT'),place)
    start=g.logic('OR',other,g.compare('EQUAL',here,0))
    rank=g.integer('SUBTRACT',g.running(start,kind='INT')[1],1)
    mixed,(rank,)=g.hold(mixed,[('INT',rank)])
    return g.switch(when,points,sort(mixed,home),'GEOMETRY'),g.switch(when,place,rank,'INT')


def combine(g,mode,old,new,first):
    """old and new are vectors from -1 to 1; the first selector starts from nothing."""
    ones=(1.,1.,1.)
    size=g.vmath('ABSOLUTE',new)
    left=g.vmath('SUBTRACT',ones,size)
    alone=g.switch(g.compare('EQUAL',mode,1),new,left,'VECTOR')
    sign=g.vmath('SIGN',g.vmath('MULTIPLY_ADD',g.vmath('SIGN',new),ones,(.5,.5,.5)))
    rows=(g.vmath('MINIMUM',g.vmath('MAXIMUM',g.vadd(old,new),(-1.,)*3),ones),
          g.vmul(g.vmul(old,left),sign),g.vmul(old,new),g.vmath('MINIMUM',old,new),g.vmath('MAXIMUM',old,new),
          g.vmath('ABSOLUTE',g.vmath('SUBTRACT',old,new)))
    return g.switch(first,g.choose(mode,rows,'VECTOR'),alone,'VECTOR')

SELECT=[('点','Geometry'),('之前','Vector'),('第一个','Bool'),*PLACES,*TOTALS]
SELECT_OUT=[('点','Geometry'),('数量','Vector')]
RANGE_KEYS=[('start','Float'),('end','Float'),('offset','Float'),('istart','Float'),('iend','Float'),('ioffset','Float'),('units','Menu'),('on','Menu'),('mode','Menu'),
            ('amount','Float'),('shape','Menu'),('smooth','Float'),('high','Float'),('low','Float'),('random','Bool'),('seed','Int')]
def range_selector(g,points,old,first,*rest):
    """How far the range reaches each unit."""
    places,totals,p=rest[:4],rest[4:8],dict(zip([k for k,_ in RANGE_KEYS],rest[8:]))
    basis=g.menu(p['on'],BASIS)
    place,count=g.choose(basis,places,'INT'),g.choose(basis,totals,'INT')
    points,place=shuffled(g,points,place,p['seed'],p['random'])
    units=g.menu(p['units'],UNITS)
    def edge(a,b):
        return g.switch(units,g.mul(g.mul(g.add(p[a],p['offset']),.01),count),g.add(p[b],p['ioffset']))
    s,e=edge('start','istart'),edge('end','iend')
    low,high=g.min(s,e),g.max(s,e)
    span=g.sub(high,low)
    middle=g.add(place,.5)
    empty=g.compare('LESS_THAN',span,1e-6,'FLOAT')
    ramp=g.clamp(g.div(g.sub(middle,low),g.max(span,1e-6)))
    ramp=g.switch(empty,ramp,g.math('GREATER_THAN',middle,low))
    square=g.clamp(g.sub(g.min(high,g.add(place,1.)),g.max(low,place)))
    peak=g.switch(empty,g.sub(1.,g.math('ABSOLUTE',g.sub(g.mul(ramp,2.),1.))),0.)
    shape=g.menu(p['shape'],SHAPES)
    raw=g.choose(shape,(square,ramp,g.sub(1.,ramp),peak,g.bezier(peak,0.,.5,.5,1.),g.bezier(peak,.5,0.,.5,1.)))
    ease_low,ease_high=g.mul(p['low'],.01),g.mul(p['high'],.01)
    eased=g.bezier(raw,g.max(ease_low,0.),g.max(g.mul(ease_low,-1.),0.),
                   g.sub(1.,g.max(ease_high,0.)),g.sub(1.,g.max(g.mul(ease_high,-1.),0.)))
    smooth=g.max(g.mul(p['smooth'],.01),1e-5)
    crisp=g.clamp(g.div(g.sub(eased,g.sub(.5,g.mul(smooth,.5))),smooth))
    v=g.mul(g.switch(g.compare('EQUAL',shape,0),eased,crisp),g.mul(p['amount'],.01))
    points,(v,)=g.hold(points,[('VECTOR',combine(g,g.menu(p['mode'],MODES),old,g.vec(v,v,v),first))])
    return points,v


WIGGLY_KEYS=[('mode','Menu'),('max','Float'),('min','Float'),('on','Menu'),('freq','Float'),('corr','Float'),('tphase','Float'),('sphase','Float'),('lock','Bool'),('seed','Int')]
def wiggly_selector(g,points,old,first,*rest):
    """Smooth random amounts, one set per axis."""
    places,zero,p=rest[:4],rest[8],dict(zip([k for k,_ in WIGGLY_KEYS],rest[9:]))
    place=g.choose(g.menu(p['on'],BASIS),places,'INT')
    time=g.sub(g.node('GeometryNodeInputSceneTime').outputs['Seconds'],zero)
    turn=1/math.tau
    t=g.madd(time,p['freq'],g.mul(p['tphase'],turn))
    s=g.madd(place,g.sub(1.,g.mul(p['corr'],.01)),g.mul(p['sphase'],turn))
    t0,s0=g.math('FLOOR',t),g.math('FLOOR',s)
    def fade(v,v0):
        f=g.sub(v,v0)
        return g.mul(g.mul(f,f),g.sub(3.,g.mul(f,2.)))
    ft,fs=fade(t,t0),fade(s,s0)
    def corner(ds,dt):return g.random('FLOAT_VECTOR',g.madd(g.add(s0,float(ds)),2099.,g.add(t0,float(dt))),p['seed'])
    def mix(a,b,f):return g.vadd(a,g.vscale(g.vmath('SUBTRACT',b,a),f))
    value=mix(mix(corner(0,0),corner(0,1),ft),mix(corner(1,0),corner(1,1),ft),fs)
    x,_,_=g.xyz(value)
    value=g.switch(p['lock'],value,g.vec(x,x,x),'VECTOR')
    low,high=g.mul(p['min'],.01),g.mul(p['max'],.01)
    value=g.vadd(g.vscale(value,g.sub(high,low)),g.vec(low,low,low))
    points,(value,)=g.hold(points,[('VECTOR',combine(g,g.menu(p['mode'],MODES),old,value,first))])
    return points,value


def expression_selector(code,fps):
    """A script becomes its own group, shared by every layer that uses the same words."""
    from . import text_expr
    def make(g,points,old,first,*rest):
        places,totals,zero,breaks,on=rest[:4],rest[4:8],rest[8],rest[9],rest[10]
        basis=g.menu(on,BASIS)
        place,count=g.choose(basis,places,'INT'),g.choose(basis,totals,'INT')
        before=g.vscale(old,100.)
        # AE counts the line breaks into textTotal, whatever it is based on.
        names=dict(textIndex=g.add(place,1.),textTotal=g.add(count,breaks),selectorValue=before,fps=fps,
                   time=g.sub(g.node('GeometryNodeInputSceneTime').outputs['Seconds'],zero))
        v=g.vscale(text_expr.nodes(g,code,names),.01)
        points,(v,)=g.hold(points,[('VECTOR',g.vmath('MINIMUM',g.vmath('MAXIMUM',v,(-1.,)*3),(1.,)*3))])
        return points,v
    return make


def code_of(g,letter):
    """A character of the plain set as its number, and its place in the set."""
    find=g.tool('FunctionNodeFindInString',{'String':PLAIN,'Search':letter})
    slot=find.outputs['First Found']
    marks=g.add(slot,-62.)
    # ! to /, : to @, [ to `, { to ~
    code=g.add(marks,33.)
    code=g.switch(g.compare('GREATER_EQUAL',marks,15.,'FLOAT'),code,g.add(marks,58.-15))
    code=g.switch(g.compare('GREATER_EQUAL',marks,22.,'FLOAT'),code,g.add(marks,91.-22))
    code=g.switch(g.compare('GREATER_EQUAL',marks,28.,'FLOAT'),code,g.add(marks,123.-28))
    code=g.switch(g.compare('GREATER_EQUAL',slot,62.,'FLOAT'),g.add(slot,48.-52),code)
    code=g.switch(g.compare('GREATER_EQUAL',slot,52.,'FLOAT'),g.add(slot,97.-26),code)
    code=g.switch(g.compare('GREATER_EQUAL',slot,26.,'FLOAT'),g.add(slot,65.),code)
    return g.switch(g.compare('EQUAL',slot,94.,'FLOAT'),code,32.)

def slot_of(g,code):
    out=g.sub(code,33.-62)
    for start,to in ((48.,52.),(58.,62.+15),(65.,0.),(91.,62.+22),(97.,26.),(123.,62.+28)):
        out=g.switch(g.compare('GREATER_EQUAL',code,start,'FLOAT'),out,g.add(code,to-start))
    return g.switch(g.compare('LESS_THAN',code,32.5,'FLOAT'),out,94.)

PICK=[('点','Geometry'),('字','String'),('字符值','Float'),('改过值','Bool'),('位移','Float'),('完整 Unicode','Bool'),('其他字','String'),
      ('字库','Geometry'),('字库中心','Vector'),('宽','Float'),('对齐','Float')]
def pick_letter(g,points,letter,code,valued,turn,full,extras,glyphs,middle,wide,cell):
    """Which glyph of the set each character shows, after Character Value and Offset."""
    find=g.tool('FunctionNodeFindInString',{'String':PLAIN,'Search':letter})
    known=g.compare('GREATER_THAN',find.outputs['Count'],0)
    code=g.round(code)
    turn=g.round(turn)
    base=g.switch(valued,find.outputs['First Found'],slot_of(g,g.clamp(code,32.,126.)))
    def wrap(start,size):return g.add(g.math('FLOORED_MODULO',g.add(g.sub(base,float(start)),turn),float(size)),float(start))
    kept=wrap(0,26)
    for start,size in ((26,26),(52,10),(62,32)):kept=g.switch(g.compare('GREATER_EQUAL',base,float(start),'FLOAT'),kept,wrap(start,size))
    kept=g.switch(g.compare('EQUAL',base,94.,'FLOAT'),kept,94.)
    out=g.switch(full,kept,slot_of(g,g.clamp(g.add(code,turn),32.,126.)))
    # Every other character brings its own neighbours along.
    far=g.tool('FunctionNodeFindInString',{'String':extras,'Search':letter})
    near=g.madd(far.outputs['First Found'],float(2*REACH+1),g.add(g.clamp(turn,-REACH,REACH),float(len(PLAIN)+REACH)))
    away=g.switch(valued,near,out)
    lost=g.compare('EQUAL',far.outputs['Count'],0)
    out=g.math('ROUND',g.switch(known,g.switch(lost,away,94.),out))
    dots=g.tool('GeometryNodeInstancesToPoints',{'Instances':glyphs}).outputs[0]
    sample=g.tool('GeometryNodeSampleIndex',{'Geometry':dots,'Value':middle,'Index':out},data_type='FLOAT_VECTOR',domain='POINT').outputs[0]
    half,_,_=g.xyz(sample)
    lean=g.mul(g.sub(wide,g.mul(half,2.)),cell)
    points,(out,lean)=g.hold(points,[('INT',out),('FLOAT',lean)])
    return points,out,lean

def wide_set(extras):
    """The glyph set used while characters change."""
    return PLAIN+''.join(chr(max(33,min(0x10ffff,ord(ch)+k))) for ch in extras for k in range(-REACH,REACH+1))


def track(g,points,x,pre,post,line,first,last,side,real,ink,count):
    points,(pre,post)=g.hold(points,[('FLOAT',pre),('FLOAT',post)])
    before,_,whole=g.running(g.add(pre,post),line)
    head=g.at(pre,first)
    # A line that wraps ends before its last space.
    index=g.node('GeometryNodeInputIndex').outputs[0]
    end=g.at(last,index,'INT')
    wrapped=g.logic('AND',g.logic('NOT',g.at(ink,end,'BOOLEAN')),g.logic('AND',g.at(real,g.integer('ADD',end,1),'BOOLEAN'),g.compare('LESS_THAN',end,g.integer('SUBTRACT',count,1))))
    end=g.integer('MAXIMUM',g.at(first,index,'INT'),g.integer('SUBTRACT',end,wrapped))
    extra=g.sub(g.at(g.add(before,pre),end),head)
    return points,g.add(x,g.sub(g.sub(g.add(before,pre),head),g.mul(extra,side)))

def line_space(g,points,amount,space,index,real,line,first):
    some=g.running(g.vmul(g.switch(real,(0.,0.,0.),amount,'VECTOR'),space),line,'FLOAT_VECTOR')[2]
    many=g.running(real,line,'INT')[2]
    per=g.vscale(some,g.div(1.,g.max(many,1.)))
    opens=g.logic('AND',g.compare('EQUAL',index,first),g.compare('GREATER_THAN',line,0))
    points,(moved,)=g.hold(points,[('VECTOR',g.running(g.switch(opens,(0.,0.,0.),per,'VECTOR'),None,'FLOAT_VECTOR')[1])])
    x,y,_=g.xyz(moved)
    return points,x,y

PIVOT=[('字形','Geometry'),('字号','Float'),('x','Float'),('y','Float'),('宽','Float'),('有墨','Bool'),('行','Int'),('词','Int'),('分组','Menu'),('对齐 X','Float'),('对齐 Y','Float')]
def pivot(g,glyphs,size,x,y,wide,ink,line,word,group,align_x,align_y):
    """The point each group turns around."""
    grouping=g.menu(group,GROUPING)
    def middle(group):
        low,_=g.extent(g.switch(ink,1e9,x),group)
        _,high=g.extent(g.switch(ink,-1e9,g.add(x,wide)),group)
        return g.mul(g.add(low,high),.5),g.sub(high,low)
    word_x,word_w=middle(g.integer('MULTIPLY_ADD',line,10007,word))
    line_x,line_w=middle(line)
    whole=g.compare('EQUAL',grouping,3)
    solid=g.tool('GeometryNodeRealizeInstances',{'Geometry':g.switch(whole,None,glyphs,'GEOMETRY')}).outputs[0]
    box=g.tool('GeometryNodeBoundBox',{'Geometry':solid,'Use Radius':False})
    ax,ay,_=g.xyz(box.outputs['Min'])
    bx,by,_=g.xyz(box.outputs['Max'])
    px=g.choose(grouping,(g.madd(wide,.5,x),word_x,line_x,g.mul(g.add(ax,bx),.5)))
    pw=g.choose(grouping,(wide,word_w,line_w,g.sub(bx,ax)))
    py=g.switch(whole,y,g.mul(g.add(ay,by),.5))
    ph=g.switch(whole,g.mul(size,CAP),g.mul(g.sub(by,ay),.5))
    return g.madd(g.mul(pw,.5),g.mul(align_x,.01),px),g.sub(py,g.mul(ph,g.mul(align_y,.01)))

def bearings(g,glyphs,x,wide,when):
    """The free space left and right of the ink of each character."""
    index=g.node('GeometryNodeInputIndex').outputs[0]
    solid=g.tool('GeometryNodeRealizeInstances',{'Geometry':g.store(g.switch(when,None,glyphs,'GEOMETRY'),'pm_text_index',index,'INT')}).outputs[0]
    dots=g.tool('GeometryNodeCurveToPoints',{'Curve':solid},mode='EVALUATED').outputs[0]
    which=g.attribute('pm_text_index','INT')
    at,_,_=g.xyz(g.node('GeometryNodeInputPosition').outputs[0])
    low,high=g.extent(at,which)
    dots,(low,high)=g.hold(dots,[('FLOAT',low),('FLOAT',high)])
    # Lined up by number, the nearest point is one of the character itself.
    row=g.tool('GeometryNodeSetPosition',{'Geometry':dots,'Position':g.vec(which)}).outputs[0]
    found=g.tool('GeometryNodeSampleNearest',{'Geometry':row,'Sample Position':g.vec(index)}).outputs[0]
    def read(v):return g.tool('GeometryNodeSampleIndex',{'Geometry':row,'Value':v,'Index':found},data_type='FLOAT',domain='POINT').outputs[0]
    return g.sub(read(low),x),g.sub(g.add(x,wide),read(high))

PATH_IN=[('点','Geometry'),('字形','Geometry'),('原 x','Float'),('路径','Object'),('反转','Bool'),('垂直','Bool'),('强制对齐','Bool'),('首字边距','Float'),('末字边距','Float'),('对齐','Float'),
         ('x','Float'),('宽','Float'),('有墨','Bool'),('真字','Bool'),('行','Int'),('中心','Vector'),('位移','Vector'),('原位','Matrix')]
def follow(g,points,glyphs,old_x,path,back,upright,force,first,last,side,x,wide,ink,real,line,centre,move,frame):
    curve=g.tool('GeometryNodeObjectInfo',{'Object':path},transform_space='RELATIVE').outputs['Geometry']
    ready=g.compare('GREATER_THAN',g.tool('GeometryNodeAttributeDomainSize',{'Geometry':curve},component='CURVE').outputs['Spline Count'],0)
    length=g.tool('GeometryNodeCurveLength',{'Curve':curve}).outputs[0]
    px,py,stack=g.xyz(centre)
    start=g.choose(g.math('ROUND',g.mul(side,2.)),(first,g.add(g.mul(length,.5),g.add(first,last)),g.add(length,last)))
    s=g.add(px,start)
    # Force Alignment: spread the line from margin to margin.
    left,right=bearings(g,glyphs,old_x,wide,force)
    low,_=g.extent(g.switch(ink,1e9,g.add(x,left)),line)
    _,high=g.extent(g.switch(ink,-1e9,g.sub(g.add(x,wide),right)),line)
    rank,_,many=g.running(real,line,'INT')
    room=g.sub(g.sub(g.add(length,last),first),g.sub(high,low))
    gap=g.div(room,g.max(g.sub(many,1.),1.))
    s=g.switch(force,s,g.add(first,g.add(g.sub(px,low),g.mul(rank,gap))))
    ring=g.tool('GeometryNodeSampleIndex',{'Geometry':curve,'Value':g.node('GeometryNodeInputSplineCyclic').outputs[0]},data_type='BOOLEAN',domain='CURVE').outputs[0]
    s=g.switch(ring,s,g.math('FLOORED_MODULO',s,g.max(length,1e-6)))
    along=g.switch(back,s,g.sub(length,s))
    inside=g.clamp(along,0.,length)
    def at(length_):
        sample=g.node('GeometryNodeSampleCurve',mode='LENGTH')
        sample.use_all_curves=False
        g.feed(sample.inputs['Curves'],curve)
        g.feed(next(i for i in sample.inputs if i.name=='Length' and i.enabled),length_)
        return sample.outputs['Position']
    # Blender blends its own tangent across whole straight segments, so measure it instead.
    tiny=g.mul(length,2e-4)
    tangent=g.vmath('NORMALIZE',g.vmath('SUBTRACT',at(g.min(g.add(inside,tiny),length)),at(g.max(g.sub(inside,tiny),0.))))
    spot=g.vadd(at(inside),g.vscale(tangent,g.sub(along,inside)))
    tx,ty,_=g.xyz(g.vscale(tangent,g.switch(back,1.,-1.)))
    angle=g.switch(upright,0.,g.math('ARCTAN2',ty,tx))
    placed=g.product(g.place(spot,g.vec(0.,0.,angle)),g.place(g.vadd(g.vec(0.,py,stack),move)))
    return g.switch(ready,frame,placed,'MATRIX')

MOVE=[('倾斜','Float'),('倾斜轴','Float'),('缩放','Vector'),('旋转','Vector'),('锚点','Vector'),('字内位置','Vector'),('斜体','Float'),('整体位移','Vector'),('位置','Matrix')]
def transform(g,skew,axis,scale,rotate,anchor,home,slant,shift,frame):
    """Order after the anchor: scale, skew, turn, move."""
    rx,ry,rz=g.xyz(rotate)
    turn=g.product(g.place(None,g.vec(rx)),g.place(None,g.vec(0.,ry)),g.place(None,g.vec(0.,0.,rz)))
    sx,sy,sz=g.xyz(scale)
    # Clockwise axis, leaning right, as in After Effects.
    t,c,s=g.math('TANGENT',skew),g.math('COSINE',axis),g.math('SINE',axis)
    tc,ts=g.mul(t,c),g.mul(t,s)
    k00,k01,k10,k11=g.sub(1.,g.mul(tc,s)),g.mul(tc,c),g.mul(g.mul(ts,s),-1.),g.madd(ts,c,1.)
    shape=g.matrix(((g.mul(k00,sx),g.mul(k10,sx),0.,0.),(g.mul(k01,sy),g.mul(k11,sy),0.,0.),(0.,0.,sz,0.),(0.,0.,0.,1.)))
    lean=g.matrix(((1.,0.,0.,0.),(slant,1.,0.,0.),(0.,0.,1.,0.),(0.,0.,0.,1.)))
    return g.product(g.place(shift),frame,turn,shape,g.place(g.vmath('SUBTRACT',home,anchor)),lean)

LETTERS=[('点','Geometry'),('可见','Bool'),('字形','Geometry'),('用哪个字','Int'),('变换','Matrix'),('序号','Int')]
def letters(g,points,seen,glyphs,pick,whole,index):
    # The fields of the layout look at neighbours, which only exist while these are points.
    points,(whole,)=g.hold(points,[('MATRIX',whole)])
    made=g.tool('GeometryNodeInstanceOnPoints',{'Points':points,'Selection':seen,'Instance':glyphs,'Pick Instance':True,'Instance Index':pick}).outputs[0]
    placed=g.tool('GeometryNodeSetInstanceTransform',{'Instances':made,'Transform':whole}).outputs[0]
    return g.store(placed,'pm_text_index',index,'INT')

def body(g,glyphs,depth,mat):
    """Filled letters, with thickness when the text object has some."""
    face=g.tool('GeometryNodeRealizeInstances',{'Geometry':g.tool('GeometryNodeFillCurve',{'Curve':glyphs}).outputs[0]}).outputs[0]
    n=g.tool('GeometryNodeExtrudeMesh',{'Mesh':face,'Individual':False,'Offset Scale':g.mul(depth,2.)})
    back=g.tool('GeometryNodeFlipFaces',{'Mesh':face}).outputs[0]
    weld=g.tool('GeometryNodeMergeByDistance',{'Geometry':g.join(back,n.outputs[0]),'Distance':1e-6}).outputs[0]
    solid=g.tool('GeometryNodeSetPosition',{'Geometry':weld,'Offset':g.vec(0.,0.,g.mul(depth,-1.))}).outputs[0]
    out=g.switch(g.compare('GREATER_THAN',depth,0.,'FLOAT'),face,solid,'GEOMETRY')
    return g.tool('GeometryNodeSetMaterial',{'Geometry':out,'Material':mat}).outputs[0]

OUTLINE=[('字形','Geometry'),('填充','Geometry'),('描边','Float'),('宽度','Float'),('颜色','Vector'),('色相','Float'),('饱和度','Float'),('亮度','Float'),('不透明度','Float'),
         ('厚度','Float'),('顺序','Menu'),('材质','Material')]
def outline(g,glyphs,fill,base,width,color,hue,sat,val,alpha,depth,order,mat):
    """A flat line along the edge of each letter. Only a layer that has one shows one, as in AE."""
    h,s,v=g.channels(g.color(*g.xyz(color)),'HSV')
    rgb=g.channels(g.color(g.math('FLOORED_MODULO',g.add(h,hue),1.),g.clamp(g.add(s,sat)),g.clamp(g.add(v,val)),1.,'HSV'))
    made=g.store(glyphs,EDGE,g.color(*(g.math('POWER',c,2.2) for c in rgb),alpha),'FLOAT_COLOR')
    # Drawn on the resting letter and moved along with it, so it scales, leans and turns like the letter.
    made=g.store(g.store(made,WIDTH,width),SEAT,g.node('GeometryNodeInstanceTransform').outputs[0],'FLOAT4X4')
    rest=g.tool('GeometryNodeSetInstanceTransform',{'Instances':made,'Transform':g.place((0.,0.,0.))}).outputs[0]
    curve=g.tool('GeometryNodeRealizeInstances',{'Geometry':rest}).outputs[0]
    normal=g.tool('GeometryNodeSetCurveNormal',{'Curve':curve,'Mode':'Z Up'}).outputs[0]
    bar=g.tool('GeometryNodeCurvePrimitiveLine',{'Start':(-.5,0,0),'End':(.5,0,0)}).outputs[0]
    sweep=g.tool('GeometryNodeCurveToMesh',{'Curve':normal,'Profile Curve':bar,'Scale':g.max(g.attribute(WIDTH),0.)})
    if 'Miter Scale' in sweep.inputs:sweep.inputs['Miter Scale'].default_value=True
    top=g.add(depth,g.mul(g.sub(g.menu(order,ORDER),.5),8e-5))
    lift=g.tool('GeometryNodeSetPosition',{'Geometry':sweep.outputs[0],'Offset':g.vec(0.,0.,top)}).outputs[0]
    spot=g.tool('FunctionNodeTransformPoint',{'Vector':g.node('GeometryNodeInputPosition').outputs[0],'Transform':g.attribute(SEAT,'FLOAT4X4')}).outputs[0]
    lift=g.tool('GeometryNodeSetPosition',{'Geometry':lift,'Position':spot}).outputs[0]
    lift=g.tool('GeometryNodeRemoveAttribute',{'Geometry':lift,'Name':SEAT}).outputs[0]
    edge=g.tool('GeometryNodeSetMaterial',{'Geometry':lift,'Material':mat}).outputs[0]
    return g.switch(g.compare('GREATER_THAN',base,0.,'FLOAT'),fill,g.join(edge,fill),'GEOMETRY')

def encoded(g,color):
    # Mixed the way AE does: on the encoded values, not in light.
    return g.vec(*(g.math('POWER',g.max(c,0.),1/2.2) for c in g.channels(color)))


# ---- one layer

def fill(tree,spec,texts):
    """The layer's own nodes, from its settings."""
    tree.nodes.clear()
    tree.is_modifier=True
    g=Builder(tree)
    entry={s.identifier:s for s in g.node('NodeGroupInput').outputs}
    mirror=lambda key:entry[spec['mirror'][key]]
    text=entry[spec['texts'][0]]
    if len(spec['texts'])>1:
        index=entry[spec['text']['text']]
        text=g.choose(g.integer('MINIMUM',g.integer('MAXIMUM',index,0),len(spec['texts'])-1),[entry[t] for t in spec['texts']],'STRING')
    join=g.node('GeometryNodeStringJoin')
    tree.links.new(g.node('FunctionNodeInputSpecialCharacters').outputs[0],join.inputs['Strings'])
    tree.links.new(text,join.inputs['Strings'])
    words=join.outputs[0]
    ruler=g.tool('GeometryNodeStringToCurves',{'String':words,'Font':mirror('font'),'Size':mirror('size'),'Character Spacing':mirror('char'),'Word Spacing':mirror('word')})
    laid=g.tool('GeometryNodeStringToCurves',{'String':text,'Font':mirror('font'),'Size':mirror('size'),'Align X':mirror('align_x'),'Align Y':mirror('align_y'),
        'Character Spacing':mirror('char'),'Word Spacing':mirror('word'),'Line Spacing':mirror('line'),'Overflow':mirror('overflow'),
        'Text Box Width':mirror('width'),'Text Box Height':mirror('height')})
    out=g.part('字符',CHARS,CHARS_OUT,characters,laid.outputs[0],ruler.outputs[0],text,laid.outputs['Line'],laid.outputs['Word'],laid.outputs['Pivot Point'])
    points,letter,index,real,ink,line,word,x,y,wide,first,last,breaks=out[:13]
    places,totals=out[13:17],out[17:21]
    # Letters turn around their own width. The spacing after them is not part of it.
    wide=g.sub(wide,g.switch(real,0.,g.mul(g.mul(g.sub(mirror('char'),1.),.5),mirror('size'))))
    zero=mirror('zero')

    active=[]
    def keep(*idents):
        """A menu nobody reads forgets its choice, so what is switched off stays plugged in."""
        from .text_anim import groups,M
        for _,table,known in groups(spec):
            for key,ident in table.items():
                if ident in idents and known[key][2]==M:g.menu(entry[ident],known[key][3])
    for a in spec['animators']:
        off=not a.get('on',True) or not a['props']
        if off:keep(*a['props'].values())
        for s in a['selectors']:
            if off or not s.get('on',True):keep(*s['props'].values())
        if off:continue
        amount,start=(1.,1.,1.),True
        for s in a['selectors']:
            if not s.get('on',True):continue
            p=s['props']
            common=(points,amount,start,*places,*totals)
            if s['kind']=='range':
                points,amount=g.part('范围选择器',[*SELECT,*RANGE_KEYS],SELECT_OUT,range_selector,*common,*(entry[p[k]] for k,_ in RANGE_KEYS))
            elif s['kind']=='wiggly':
                points,amount=g.part('摆动选择器',[*SELECT,('零点','Float'),*WIGGLY_KEYS],SELECT_OUT,wiggly_selector,*common,zero,*(entry[p[k]] for k,_ in WIGGLY_KEYS))
            else:
                from . import text_expr
                code=s.get('code') or text_expr.DEFAULT
                # A script Blender cannot run leaves the selection alone instead of guessing.
                if text_expr.problem(code):continue
                fps=float(spec.get('fps') or 24)
                name='表达式 '+hashlib.md5(f'{fps}|{code}'.encode()).hexdigest()[:10]
                points,amount=g.part(name,[*SELECT,('零点','Float'),('换行数','Int'),('依据','Menu')],SELECT_OUT,expression_selector(code,fps),*common,zero,breaks,entry[p['on']])
            start=False
        x_=g.xyz(amount)[0] if is_socket(amount) else 1.
        active.append((a['props'],amount,x_))

    # Letters that change
    swap=[(p,s) for p,_,s in active if {'char_offset','char_value'}&set(p)]
    glyphs,pick,lean=laid.outputs[0],index,0.
    spec.pop('extras',None)
    if swap:
        extras=''.join(dict.fromkeys(ch for t in texts for ch in t if ch not in PLAIN and ch not in '\n\t\u3000'))[:200]
        spec['extras']=extras
        store=g.tool('GeometryNodeStringToCurves',{'String':wide_set(extras),'Font':mirror('font'),'Size':mirror('size')})
        glyphs=store.outputs[0]
        code=g.part('字符编码',[('字','String')],[('编码','Float')],code_of,letter)
        # A value is reached through the codes in between, as in After Effects.
        turn,full,valued,cell=0.,False,False,0.
        for p,s in swap:
            if 'char_range' in p:full=g.compare('EQUAL',g.menu(entry[p['char_range']],RANGE),1)
            if 'char_value' in p:code,valued=g.lerp(code,entry[p['char_value']],s),True
            if 'char_offset' in p:turn=g.madd(entry[p['char_offset']],s,turn)
            if 'char_align' in p and not is_socket(cell):cell=g.mul(g.menu(entry[p['char_align']],CELL),.5)
            elif 'char_align' in p:keep(p['char_align'])
        points,pick,lean=g.part('换字',PICK,[('点','Geometry'),('用哪个字','Int'),('偏','Float')],pick_letter,
            points,letter,code,valued,turn,full,extras,glyphs,store.outputs['Pivot Point'],wide,cell)

    # Tracking and line spacing move everything that follows
    pre=post=down_x=down_y=0.
    side=mirror('side')
    if spec.get('kern'):
        table=mirror('kern')
        size=g.tool('FunctionNodeStringLength',{'String':table}).outputs[0]
        spot=index
        if len(spec['texts'])>1:
            now=g.integer('MINIMUM',g.integer('MAXIMUM',entry[spec['text']['text']],0),len(spec['texts'])-1)
            spot=g.integer('ADD',index,g.integer('MULTIPLY',now,g.integer('DIVIDE',size,KERN*len(spec['texts']))))
        cell=g.tool('FunctionNodeSliceString',{'String':table,'Position':g.integer('MULTIPLY',spot,KERN),'Length':KERN}).outputs[0]
        post=g.mul(g.tool('FunctionNodeStringToValue',{'String':cell},data_type='FLOAT').outputs[0],mirror('size'))
    for p,v,s in active:
        if 'track' in p:
            t=g.mul(g.switch(real,0.,entry[p['track']]),s)
            before=g.choose(g.menu(entry[p['track_type']],TRACK),(.5,1.,0.)) if 'track_type' in p else .5
            pre=g.madd(t,before,pre)
            post=g.madd(t,g.sub(1.,before),post)
        if 'line_spacing' in p:
            points,sx,sy=g.part('行距',[('点','Geometry'),('数量','Vector'),('行距','Vector'),('序号','Int'),('真字','Bool'),('行','Int'),('行首','Int')],
                [('点','Geometry'),('x','Float'),('y','Float')],line_space,points,v,entry[p['line_spacing']],index,real,line,first)
            down_x,down_y=g.add(down_x,sx),g.add(down_y,sy)
        if 'line_anchor' in p:
            on=g.compare('NOT_EQUAL',g.at(s,first) if is_socket(s) else s,0.,'FLOAT')
            side=g.switch(on,side,g.mul(entry[p['line_anchor']],.01))
    if is_socket(pre) or is_socket(post):
        points,x=g.part('字距',[('点','Geometry'),('x','Float'),('之前','Float'),('之后','Float'),('行','Int'),('行首','Int'),('行尾','Int'),('对齐','Float'),('真字','Bool'),('有墨','Bool'),('点数','Int')],
            [('点','Geometry'),('x','Float')],track,points,x,pre,post,line,first,last,side,real,ink,g.integer('ADD',totals[0],breaks))
    plain_x=out[7]
    x,y=g.add(x,down_x),g.sub(y,down_y)
    points,(x,y)=g.hold(points,[('FLOAT',x),('FLOAT',y)])
    more=spec['more']
    px,py=g.part('锚点分组',PIVOT,[('x','Float'),('y','Float')],pivot,laid.outputs[0],mirror('size'),x,y,wide,ink,line,word,entry[more['group']],entry[more['group_x']],entry[more['group_y']])

    # Motion of each character
    move=anchor=scale=rotate=None
    skew=axis=0.
    alpha=fill_alpha=edge_alpha=1.
    # color so far, share of the original, hue, saturation, brightness
    encode=lambda socket:g.part('编码颜色',[('颜色','Color')],[('颜色','Vector')],encoded,socket)
    paint={'fill':[None,1.,0.,0.,0.],'stroke':[encode(entry[more['stroke_color']]),1.,0.,0.,0.]}
    base_width=width=entry[more['stroke']]
    for p,v,s in active:
        part=lambda key:g.vmul(entry[p[key]],v)
        if 'position' in p:move=g.vadd(move,part('position'))
        if 'anchor' in p:anchor=g.vadd(anchor,part('anchor'))
        if 'rotation' in p:rotate=g.vadd(rotate,part('rotation'))
        if 'scale' in p:
            k=g.vscale(g.vmath('SUBTRACT',entry[p['scale']],(100.,)*3),.01)
            scale=g.vmul(scale,g.vmath('MULTIPLY_ADD',k,v,(1.,1.,1.)))
        if 'skew' in p:skew=g.madd(entry[p['skew']],s,skew)
        if 'skew_axis' in p:axis=g.madd(entry[p['skew_axis']],s,axis)
        def fade(old,key):return g.clamp(g.mul(old,g.madd(g.madd(entry[p[key]],.01,-1.),s,1.)))
        if 'opacity' in p:alpha=fade(alpha,'opacity')
        if 'fill_opacity' in p:fill_alpha=fade(fill_alpha,'fill_opacity')
        if 'stroke_opacity' in p:edge_alpha=fade(edge_alpha,'stroke_opacity')
        if 'stroke_width' in p:width=g.madd(entry[p['stroke_width']],s,width)
        for name,row in paint.items():
            if name+'_color' in p:
                share=g.clamp(s)
                keep=g.sub(1.,share)
                tint=encode(entry[p[name+'_color']])
                row[0]=g.vscale(tint,share) if row[0] is None else g.vadd(g.vscale(row[0],keep),g.vscale(tint,share))
                row[1]=g.mul(row[1],keep)
            for k,key,unit in ((2,'_hue',1/math.tau),(3,'_sat',.01),(4,'_val',.01)):
                if name+key in p:row[k]=g.madd(g.mul(entry[p[name+key]],unit),s,row[k])
    stack=g.mul(index,1e-5)
    home=g.vec(g.sub(g.add(x,lean),px),g.sub(y,py),0.)
    flat=g.vec(px,py,stack)
    frame=g.place(g.vadd(flat,move) if move is not None else flat)
    way=spec['path']
    frame=g.part('路径',PATH_IN,[('位置','Matrix')],follow,points,laid.outputs[0],plain_x,*(entry[way[k]] for k in ('path','reverse','upright','force','first','last')),mirror('side'),
        x,wide,ink,real,line,flat,move if move is not None else (0.,0.,0.),frame)
    whole=g.part('变换',MOVE,[('变换','Matrix')],transform,skew,axis,scale if scale is not None else (1.,1.,1.),rotate if rotate is not None else (0.,0.,0.),
        anchor if anchor is not None else (0.,0.,0.),home,mirror('shear'),mirror('shift'),frame)

    # Drawing
    seen=real
    if is_socket(alpha):seen=g.logic('AND',seen,g.compare('GREATER_THAN',alpha,.0005,'FLOAT'))
    made=g.part('摆放',LETTERS,[('字形','Geometry')],letters,points,seen,glyphs,pick,whole,index)
    drawn=made
    color,keep,hue,sat,val=paint['fill']
    clear=g.mul(alpha,fill_alpha)
    if is_socket(clear):drawn=g.store(drawn,FADE,g.sub(1.,clear))
    if color is not None:drawn=g.store(g.store(drawn,TINT,color,'FLOAT_VECTOR'),SHARE,g.sub(1.,keep))
    if any(map(is_socket,(hue,sat,val))):drawn=g.store(drawn,HSB,g.vec(hue,sat,val),'FLOAT_VECTOR')
    if spec['paints']:
        flag=g.tool('FunctionNodeSliceString',{'String':mirror('slots'),'Position':index,'Length':1}).outputs[0]
        drawn=g.store(drawn,SLOT,g.tool('FunctionNodeFindInString',{'String':PLAIN,'Search':flag}).outputs['First Found'],'INT')
    out=g.part('填充',[('字形','Geometry'),('厚度','Float'),('材质','Material')],[('字','Geometry')],body,drawn,mirror('depth'),mirror('fill_mat'))
    for k,ident in enumerate(spec['paints'],1):
        out=g.tool('GeometryNodeSetMaterial',{'Geometry':out,'Selection':g.compare('EQUAL',g.attribute(SLOT,'INT'),k),'Material':entry[ident]}).outputs[0]
    color,_,hue,sat,val=paint['stroke']
    out=g.part('描边',OUTLINE,[('字','Geometry')],outline,made,out,base_width,width,color,hue,sat,val,g.mul(alpha,edge_alpha),mirror('depth'),entry[more['order']],mirror('edge_mat'))
    g.feed(g.node('NodeGroupOutput').inputs[0],out)
