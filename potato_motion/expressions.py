"""Property expressions compiled to Blender simple drivers. No script execution."""
import ast
import json
import math
import re
import uuid
import bpy
from bpy.props import StringProperty, EnumProperty, BoolProperty
from . import workarea
from . import animated, curves, RelatedCurve, check_channel, props, factor, key_data, write_key, opacity, has_opacity, layer_props

PREFIX='pmx_'
# Relative effects use Blender's second transform, leaving the animated
# channel available to native transforms, auto-key and the panel.
DELTA={'location':'delta_location','rotation_euler':'delta_rotation_euler','scale':'delta_scale'}

def raw_driver(owner,path,i):
    ad=owner.animation_data
    return next((c for c in ad.drivers if c.data_path==path and c.array_index==i),None) if ad else None

def tag(fc):
    if fc:
        for v in fc.driver.variables:
            if re.fullmatch('pmx_[0-9a-f]{16}',v.name):
                return v.name
    return ''

def metadata(fc):
    key=tag(fc)
    if key:
        try:return json.loads(fc.id_data[key])
        except (KeyError,TypeError,ValueError):pass
    return {}

def driver(owner,path,i):
    fc=raw_driver(owner,path,i)
    if fc and metadata(fc).get('proxy'):return None
    if not fc and path in DELTA:
        offset=raw_driver(owner,DELTA[path],i)
        if metadata(offset).get('proxy')==path:return offset
    return fc

def blocked(owner,path,i):
    ad=owner.animation_data
    return ad and any(c.data_path==path and (i<0 or c.array_index==i)
                      and not (c.mute and tag(c)) for c in ad.drivers)

def neutral(path):return 1.0 if path=='scale' else 0.0

def restore(dst,info):
    owner,path,i=dst
    if info.get('proxy'):assign(owner,DELTA[path],i,neutral(path))
    else:assign(*dst,info['base'])

def relative(source,path,axis):
    # Factor out exactly one occurrence of the base, never a time remap,
    # shared variable or a formula that replaces the property's value.
    base={'location':'transform.position','scale':'transform.scale','rotation_euler':'transform.rotation'}[path]
    tree=parse(source)
    node=tree[-1].value
    if isinstance(node,(ast.List,ast.Tuple)) and axis<len(node.elts):
        node=tree[-1].value=node.elts[axis]
    while isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Mult,ast.Div) if path=='scale' else (ast.Add,ast.Sub)):
        node=node.left
    if isinstance(node,ast.Subscript) and literal(node.slice)==axis:node=node.value
    if ast.unparse(node) not in ('value',base) and not (
            isinstance(node,ast.Call) and ast.unparse(node.func)=='wiggle'):return False
    for line in tree:
        for item in ast.walk(line):
            if item is node:continue
            if isinstance(item,ast.Name) and item.id in ('value','valueAtTime','velocity','speed','loopIn','loopOut','key','numKeys'):return False
            if isinstance(item,ast.Attribute) and ast.unparse(item)==base:return False
            if isinstance(item,ast.Call) and ast.unparse(item.func)=='wiggle':return False
    return True

def available_delta(dst):
    owner,path,i=dst
    if not isinstance(owner,bpy.types.Object) or path not in DELTA:return False
    if path=='rotation_euler' and owner.rotation_mode in ('QUATERNION','AXIS_ANGLE'):return False
    delta=DELTA[path]
    if any(c.data_path==delta and c.array_index==i for c in curves(owner)):return False
    existing=raw_driver(owner,delta,i)
    if existing:return metadata(existing).get('proxy')==path
    return read(owner,delta,i)==neutral(path)

def read(owner,path,i):
    raw=owner.path_resolve(path)
    return float(raw[i] if hasattr(raw,'__len__') else raw)

def assign(owner,path,i,value):
    raw=owner.path_resolve(path)
    if hasattr(raw,'__len__'):raw[i]=value
    else:
        head,_,field=path.rpartition('.')
        obj=owner.path_resolve(head) if head else owner
        if field.endswith('"]'):
            obj[json.loads(field[1:-1])]=value
        else:setattr(obj,field,int(value) if isinstance(raw,int) else value)

def endpoint(scene,token,output=False):
    name,path,i=token
    ob=scene.objects.get(name)
    if not ob:raise ValueError('图层不存在')
    if output and (ob.pm_lock or not ob.is_editable):raise ValueError('图层已锁定')
    owner=ob
    if path.startswith('@'):
        fc=next((c for c in animated(ob) if c.data_path==path and c.array_index==i),None)
        if not isinstance(fc,RelatedCurve):raise ValueError('找不到动画通道')
        if output:check_channel(fc)
        owner,path=fc.owner,fc.curve.data_path
    elif path=='color' and i<0:i=3
    elif path not in {p for p,_,_ in props(ob)} and not any(c.data_path==path and c.array_index==i for c in animated(ob)):
        raise ValueError('未知属性')
    raw=owner.path_resolve(path)
    if isinstance(raw,str):raise ValueError('仅支持数值属性')
    indices=list(range(len(raw))) if i<0 and hasattr(raw,'__len__') else [max(0,i)]
    if output and (not owner.is_editable or (owner.animation_data and owner.animation_data.nla_tracks)):
        raise ValueError('链接或 NLA 通道不能写入')
    result=[]
    for j in indices:
        read(owner,path,j)
        if output:
            if metadata(raw_driver(owner,path,j)).get('proxy'):
                raise ValueError('增量通道正在承载基础属性的表达式')
            c=driver(owner,path,j)
            if c and not metadata(c):raise ValueError('已有其他驱动器，未覆盖')
            if any(c.lock for c in curves(owner) if c.data_path==path and c.array_index==j):
                raise ValueError('动画通道已锁定')
            if owner==ob and path in ('location','rotation_euler','scale') and getattr(ob,'lock_'+path.split('_')[0])[j]:
                raise ValueError('变换轴已锁定')
        result.append((owner,path,j))
    return result

def refpath(owner,path,i):
    return path+('['+str(i)+']' if hasattr(owner.path_resolve(path),'__len__') else '')

def verify_link(dst,src):
    # Transform drivers depend on the final transform, including parents.
    owner,path,i=dst
    transform=isinstance(owner,bpy.types.Object) and path in {p for p,_,_ in props(owner) if p!='color'}
    def common(o,p):
        return isinstance(o,bpy.types.Object) and p.split('[')[0] in {q for q,_,_ in props(o) if q!='color'}
    seen=set()
    def visit(obj,rna):
        if not obj or (obj,rna) in seen:return
        seen.add((obj,rna))
        spatial=common(obj,rna)
        if obj==owner and (rna==refpath(*dst) or (spatial and transform)):
            raise ValueError('会产生循环依赖，请换一个控制属性')
        if spatial:
            visit(obj.parent,'location')
            for con in obj.constraints:visit(getattr(con,'target',None),'location')
        ad=getattr(obj,'animation_data',None)
        if ad:
            for fc in ad.drivers:
                if not ((spatial and common(obj,fc.data_path)) or rna in (fc.data_path,fc.data_path+'['+str(fc.array_index)+']')):continue
                for v in fc.driver.variables:
                    for t in v.targets:
                        if t.id:visit(t.id,t.data_path if v.type=='SINGLE_PROP' else 'location')
    visit(src[0],refpath(*src))

def num(v):
    if not math.isfinite(v) or abs(v)>1.e15:raise ValueError('数值超出范围')
    return format(v,'.13g')

def vec(fn,*args):
    sizes={len(a) for a in args if isinstance(a,list)}
    if not sizes:return fn(*args)
    if len(sizes)!=1:raise ValueError('向量维度不匹配')
    return [fn(*(a[i] if isinstance(a,list) else a for a in args)) for i in range(sizes.pop())]

def bounded(x):
    if not isinstance(x,str) or len(x)>255:raise ValueError('单个驱动器过长，请简化表达式')
    return x

def parse(source):
    if not source.strip() or len(source)>1800:raise ValueError('请输入表达式，最多 1800 字符')
    source=re.sub(r'(?m)(^|;)\s*(?:var|let|const)\s+',r'\1',source).strip()
    # AE-style final ternary for scalar or vector results.
    if '?' in source:
        prefix,sep,last=source.rpartition(';')
        match=re.fullmatch(r'([^?"\']+)\?([^:?"\']+):([^?"\']+)',last)
        if match:source=prefix+sep+'('+match[2]+' if '+match[1]+' else '+match[3]+')'
    try:tree=ast.parse(source,mode='exec')
    except (SyntaxError,RecursionError):raise ValueError('表达式语法错误')
    if not tree.body or len(list(ast.walk(tree)))>220 or not isinstance(tree.body[-1],ast.Expr):
        raise ValueError('最后一项应为结果数值或向量')
    return tree.body

def literal(node):
    if isinstance(node,ast.Constant) and isinstance(node.value,(str,int)):return node.value
    raise ValueError('这里需要固定名称或序号')

class Compiler:
    # Inputs and output are in panel units (degrees, percent, Blender units).
    def __init__(self,scene,token,dst,base):
        self.scene,self.token,self.dst,self.base=scene,token,dst,base
        self.owner,self.path,self.i=dst
        self.unit=factor(self.path,self.i)
        self.fps=num(scene.render.fps/scene.render.fps_base)
        self.track=next((c for c in curves(self.owner) if c.data_path==self.path and c.array_index==self.i and c.keyframe_points),None)
        self.inputs=[]
        self.samples=[]
        from .motion_tools import layer_order
        self.layers=list(layer_order(scene.objects,scene))
        self.names={'time':'(frame/'+self.fps+')','frame':'frame','pi':'pi','index':str(self.layers.index(scene.objects[token[0]])+1),
                    'axis':str(self.i),'numKeys':str(len(self.track.keyframe_points) if self.track else 0)}
        self.seed=1
        self.timeless=False
    def reference(self,src):
        verify_link(self.dst,src)
        if src not in self.inputs:self.inputs.append(src)
        raw='v%d'%self.inputs.index(src)
        # A pick whip reads the effect as well as its editable base. Include
        # the neutral slot so adding a motion after linking also works.
        if available_delta(src):
            owner,path,i=src
            delta=(owner,DELTA[path],i)
            if delta not in self.inputs:self.inputs.append(delta)
            raw='(%s%sv%d)'%(raw,'*' if path=='scale' else '+',self.inputs.index(delta))
        return '(%s*%s)'%(raw,num(factor(src[1],src[2])))
    def sample(self,expr,track=None):
        track=track or self.track
        if not track:return num(self.base*self.unit)
        if track.modifiers or track.sampled_points or track.mute:raise ValueError('暂不支持采样含修改器、静音或烘焙的曲线')
        item=(bounded(expr),track)
        if item not in self.samples:self.samples.append(item)
        return '(k%d*%s)'%(self.samples.index(item),num(factor(track.data_path,track.array_index)))
    def layer(self,node):
        if isinstance(node,ast.Name) and node.id=='thisLayer':return self.scene.objects[self.token[0]]
        if isinstance(node,ast.Attribute) and node.attr=='transform':return self.layer(node.value)
        if isinstance(node,ast.Call) and ast.unparse(node.func) in ('thisComp.layer','layer') and len(node.args)==1:
            key=literal(node.args[0])
            if isinstance(key,int) and 1<=key<=len(self.layers):return self.layers[key-1]
            ob=self.scene.objects.get(str(key))
            if ob:return ob
        raise ValueError('找不到引用的图层')
    def channels(self,node):
        ob=self.layer(node.value)
        key=node.attr
        path={'position':'location','rotation':'rotation_euler','orientation':'rotation_euler','xRotation':'rotation_euler',
              'yRotation':'rotation_euler','zRotation':'rotation_euler','scale':'scale','opacity':'color'}.get(key)
        if not path:raise ValueError('不支持的图层属性 '+key)
        if path=='rotation_euler' and ob.rotation_mode in ('AXIS_ANGLE','QUATERNION'):raise ValueError('请引用欧拉旋转图层')
        axes={'xRotation':[0],'yRotation':[1],'zRotation':[2],'opacity':[3]}.get(key,range(3))
        return [(ob,path,i) for i in axes]
    def eval_node(self,n):
        ev=self.eval_node
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):return num(n.value)
        if isinstance(n,ast.Name):
            if n.id=='value':return self.sample('frame')
            if n.id in ('velocity','speed'):
                a,b=self.sample('frame+.01'),self.sample('frame-.01')
                v=f'(({a}-{b})*50*{self.fps})'
                return v if n.id=='velocity' else f'abs({v})'
            if n.id=='link':
                c=driver(*self.dst)
                var=c.driver.variables.get('v0') if c else None
                if not var or not var.targets[0].id:raise ValueError('请先拖动绑定来源')
                t=var.targets[0]
                match=re.fullmatch(r'(.+)\[(\d+)\]',t.data_path)
                p,j=(match[1],int(match[2])) if match else (t.data_path,0)
                owner=t.id
                if p.startswith('node_tree.'):
                    owner=owner.node_tree
                    p=p[10:]
                return self.reference((owner,p,j))
            if n.id in self.names:return self.names[n.id]
        if isinstance(n,(ast.List,ast.Tuple)) and 1<=len(n.elts)<=4:
            return [bounded(ev(i)) for i in n.elts]
        if isinstance(n,ast.Subscript):
            j=literal(n.slice)
            if type(j)!=int or not 0<=j<4:raise ValueError('轴序号超出范围')
            if ast.unparse(n.value) in ('value',{'location':'transform.position','scale':'transform.scale','rotation_euler':'transform.rotation'}.get(self.path)):
                if j==self.i:return self.sample('frame')
                v=self.owner.path_resolve(self.path)
                if not hasattr(v,'__len__') or j>=len(v):raise ValueError('属性没有该轴')
                fc=next((c for c in curves(self.owner) if (c.data_path,c.array_index)==(self.path,j) and c.keyframe_points),None)
                if fc:return self.sample('frame',fc)
                return num(metadata(driver(self.owner,self.path,j)).get('base',v[j])*factor(self.path,j))
            if isinstance(n.value,ast.Attribute):return self.reference(self.channels(n.value)[j])
            a=ev(n.value)
            if not isinstance(a,list):raise ValueError('只能索引向量')
            return a[j]
        if isinstance(n,ast.Attribute):
            if ast.unparse(n)=={'location':'transform.position','scale':'transform.scale','rotation_euler':'transform.rotation','color':'transform.opacity'}.get(self.path):return self.sample('frame')
            special={'thisComp.numLayers':str(len(self.scene.objects)),'thisComp.duration':num((lambda a,b:b-a+1)(*workarea.comp(self.scene))/float(self.fps)),
                     'project.numItems':str(len(bpy.data.objects)),'project.bitsPerChannel':self.scene.render.image_settings.color_depth,
                     'Math.PI':'pi','thisComp.frameDuration':'(1/'+self.fps+')','thisComp.frameRate':self.fps,
                     'thisComp.width':str(self.scene.render.resolution_x),'thisComp.height':str(self.scene.render.resolution_y)}
            if ast.unparse(n) in special:return special[ast.unparse(n)]
            if n.attr in ('time','value') and isinstance(n.value,ast.Call) and ast.unparse(n.value.func)=='key':
                if not self.track:raise ValueError('请先设置关键帧')
                idx=len(self.track.keyframe_points) if ast.unparse(n.value.args[0])=='numKeys' else literal(n.value.args[0])
                if not 1<=idx<=len(self.track.keyframe_points):raise ValueError('关键帧序号超出范围')
                p=self.track.keyframe_points[idx-1].co
                return num(p.x/float(self.fps) if n.attr=='time' else p.y*self.unit)
            a=[self.reference(c) for c in self.channels(n)]
            return a[0] if len(a)==1 else a
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.USub,ast.UAdd)):
            return vec(lambda a:bounded('(-'+a+')') if isinstance(n.op,ast.USub) else a,ev(n.operand))
        if isinstance(n,ast.BinOp):
            op={ast.Add:'+',ast.Sub:'-',ast.Mult:'*',ast.Div:'/',ast.Mod:'fmod',ast.Pow:'pow'}.get(type(n.op))
            if op:
                def binary(a,b):
                    if op in ('/','fmod') and b=='0':raise ValueError('除数不能为 0')
                    return bounded('('+a+op+b+')' if len(op)==1 else op+'('+a+','+b+')')
                return vec(binary,ev(n.left),ev(n.right))
        if isinstance(n,ast.Compare) and len(n.ops)==1:
            op={ast.Lt:'<',ast.Gt:'>',ast.Eq:'==',ast.NotEq:'!=',ast.LtE:'<=',ast.GtE:'>='}.get(type(n.ops[0]))
            if op:return bounded('('+ev(n.left)+op+ev(n.comparators[0])+')')
        if isinstance(n,ast.IfExp):return vec(lambda a,b,c:bounded(f'({a} if {b} else {c})'),ev(n.body),ev(n.test),ev(n.orelse))
        if isinstance(n,ast.Call) and not n.keywords:
            f=ast.unparse(n.func).removeprefix('Math.')
            if f in ('rgbToHsl','hslToRgb','hexToRgb'):
                import colorsys
                color=ast.literal_eval(n.args[0])
                if f=='hexToRgb':
                    rgb=bytes.fromhex(color.lstrip('#'))
                    if len(rgb)!=3:raise ValueError('需要六位颜色值')
                    return [num(v/255) for v in rgb]
                a,b,c=map(float,color)
                if f=='rgbToHsl':
                    h,l,s=colorsys.rgb_to_hls(a,b,c)
                    return list(map(num,(h,s,l)))
                return list(map(num,colorsys.hls_to_rgb(a,c,b)))
            if f in ('loopOut','loopIn'):
                if not self.track or len(self.track.keyframe_points)<2:raise ValueError('循环至少需要两个关键帧')
                mode=literal(n.args[0]) if n.args else 'cycle'
                if len(n.args)>2:raise ValueError('循环参数过多')
                count=literal(n.args[1]) if len(n.args)>1 else 0
                ks=self.track.keyframe_points
                if not 0<=count<len(ks):raise ValueError('循环区间超出范围')
                out=f=='loopOut'
                a,b=(ks[-count-1] if out and count else ks[0]),(ks[count] if not out and count else ks[-1])
                lo,hi,span=num(a.co.x),num(b.co.x),num(b.co.x-a.co.x)
                if span=='0':raise ValueError('循环区间长度为零')
                dt=f'(frame-({lo}))' if out else f'({hi}-frame)'
                step=f'fmod({dt},{span})'
                if mode=='pingpong':step=f'({span}-abs(fmod({dt},2*{span})-{span}))'
                elif mode not in ('cycle','offset'):raise ValueError('循环支持 cycle、pingpong 和 offset')
                cond=f'frame>{hi}' if out else f'frame<{lo}'
                source=f'{lo}+{step}' if out else f'{hi}-{step}'
                v=self.sample(f'{source} if {cond} else frame')
                if mode=='offset':
                    v=f'({v}+({num((b.co.y-a.co.y)*self.unit*(1 if out else -1))}*floor({dt}/{span}) if {cond} else 0))'
                return v
            if isinstance(n.func,ast.Call) and ast.unparse(n.func.func)=='effect' and len(n.func.args)==1:
                key=literal(n.func.args[0])
                obj=self.scene.objects[self.token[0]]
                if not isinstance(key,str) or not isinstance(obj.get(key),(int,float)):raise ValueError('找不到数值控制器')
                return self.reference((obj,'["'+bpy.utils.escape_identifier(key)+'"]',0))
            if f=='effect' and len(n.args)==1:
                key=literal(n.args[0])
                obj=self.scene.objects[self.token[0]]
                if not isinstance(key,str) or not isinstance(obj.get(key),(int,float)):raise ValueError('找不到数值控制器')
                return self.reference((obj,'["'+bpy.utils.escape_identifier(key)+'"]',0))
            args=[ev(a) for a in n.args]
            if f=='lookAt' and len(args)==2 and all(isinstance(v,list) and len(v)==3 for v in args):
                x,y,z=[f'({b}-{a})' for a,b in zip(*args)]
                # Blender cameras point along local -Z with local Y up.
                return [bounded(f'degrees(atan2(sqrt(pow({x},2)+pow({y},2)),-{z}))'),'0',bounded(f'degrees(atan2(-{x},{y}))')]
            if f=='normalize' and len(args)==1 and isinstance(args[0],list):
                length='sqrt('+'+'.join(f'pow({a},2)' for a in args[0])+')'
                return [bounded(f'({a}/max(0.000001,{length}))') for a in args[0]]
            if f=='cross' and len(args)==2 and all(isinstance(v,list) and len(v)==3 for v in args):
                a,b=args
                return [bounded(f'({a[j]}*{b[k]}-{a[k]}*{b[j]})') for j,k in ((1,2),(2,0),(0,1))]
            if f=='valueAtTime' and len(args)==1:return self.sample(f'({args[0]})*{self.fps}')
            if f in ('velocityAtTime','speedAtTime') and len(args)==1:
                x=f'({args[0]})*{self.fps}'
                v='(('+self.sample(x+'+.01')+'-'+self.sample(x+'-.01')+')*'+self.fps+'*50)'
                return v if f=='velocityAtTime' else 'abs('+v+')'
            if f in ('framesToTime','timeToFrames') and len(args)==1:
                return '('+args[0]+('/' if f=='framesToTime' else '*')+self.fps+')'
            if f in ('wiggle','random') and len(args) in (1,2):
                # Deterministic band-limited motion, independent per component.
                phase=num(self.i*13.749+self.seed*2.414)
                if f=='random':
                    low,high=('0',args[0]) if len(args)==1 else args
                    clock='0' if self.timeless else 'frame'
                    return f'lerp({low},{high},abs(fmod(sin({clock}+{phase})*43758.5453,1)))'
                freq,amp=args
                t=f'(frame/{self.fps}*{freq}*4.1+{phase})'
                return vec(lambda a:bounded(f'({self.sample("frame")}+{a}*(.65*sin({t})+.35*sin(1.731*{t})))'),amp)
            if f in ('linear','ease','easeIn','easeOut') and len(args) in (3,5):
                t,lo,hi,a,b=args if len(args)==5 else (args[0],'0','1',*args[1:])
                p=f'clamp(({t}-({lo}))/({hi}-({lo})),0,1)'
                if f=='ease':p=f'smoothstep({lo},{hi},{t})'
                elif f=='easeIn':p=f'pow({p},2)'
                elif f=='easeOut':p=f'(1-pow(1-{p},2))'
                return vec(lambda x,y:bounded(f'lerp({x},{y},{p})'),a,b)
            if f in ('length','dot') and len(args) in (1,2) and isinstance(args[0],list):
                a=args[0]
                b=args[1] if len(args)==2 else ['0']*len(a)
                if len(a)!=len(b):raise ValueError('向量维度不匹配')
                if f=='dot':return bounded('('+'+'.join(f'{x}*{y}' for x,y in zip(a,b))+')')
                return bounded('sqrt('+'+'.join(f'pow({x}-{y},2)' for x,y in zip(a,b))+')')
            f={'degreesToRadians':'radians','radiansToDegrees':'degrees'}.get(f,f)
            if (f in ('sin','cos','tan','asin','acos','atan','abs','radians','degrees','sqrt','log','exp','floor','ceil','round','trunc') and len(args)==1 or
                f in ('atan2','pow','fmod') and len(args)==2 or f in ('min','max') and 2<=len(args)<=8 or
                f in ('lerp','clamp','smoothstep') and len(args)==3):
                return vec(lambda *a:bounded(f+'('+','.join(a)+')'),*args)
        raise ValueError('不支持的表达式片段 '+ast.unparse(n)[:40])
    def compile(self,source):
        body=parse(source)
        for line in body[:-1]:
            if isinstance(line,ast.Assign) and len(line.targets)==1 and isinstance(line.targets[0],ast.Name):
                self.names[line.targets[0].id]=self.eval_node(line.value)
            elif isinstance(line,ast.Expr) and isinstance(line.value,ast.Call) and ast.unparse(line.value.func)=='seedRandom':
                self.seed=int(literal(line.value.args[0]))
                self.timeless=len(line.value.args)>1 and ast.unparse(line.value.args[1]) in ('true','True','1')
            elif isinstance(line,ast.Expr) and isinstance(line.value,ast.Call) and ast.unparse(line.value.func)=='posterizeTime':
                speed=self.eval_node(line.value.args[0])
                self.names['time']=bounded(f'(floor(frame/{self.fps}*{speed})/{speed})')
            else:raise ValueError('中间语句只允许变量赋值或 posterizeTime')
        result=self.eval_node(body[-1].value)
        if isinstance(result,list):result=result[self.i]
        return bounded('('+result+')/'+num(self.unit))

def addvar(dr,name,owner,path):
    if getattr(owner,'is_embedded_data',False):
        parent=next((p for p in (*bpy.data.materials,*bpy.data.lights,*bpy.data.worlds) if p.node_tree==owner),None)
        if not parent:raise ValueError('暂不支持该内部节点树')
        owner,path=parent,'node_tree'+('' if path.startswith('[') else '.')+path
    v=dr.variables.new()
    v.name=name
    v.type='SINGLE_PROP'
    t=v.targets[0]
    t.id_type=owner.id_type
    t.id=owner
    t.data_path=path

def array_index(owner,path,i):
    return i if hasattr(owner.path_resolve(path),'__len__') else -1

def sampler(fc,j):
    v=fc.driver.variables.get('k'+str(j))
    ob=v.targets[0].id if v else None
    if isinstance(ob,bpy.types.Object) and ob.get('_pm_sampler')==tag(fc):
        return driver(ob,'location',0)

def remove(dst):
    owner,path,i=dst
    fc=driver(*dst)
    info=metadata(fc)
    if not info:return
    key=tag(fc)
    helpers=[h.id_data for j in range(16) if (h:=sampler(fc,j))]
    owner.driver_remove(fc.data_path,array_index(*dst))
    for ob in helpers:
        if (not ob.users_collection and not ob.library and ob.type=='EMPTY' and ob.users==int(ob.use_fake_user)
                and ob.name.startswith('.PM Sample ') and ob.animation_data and not ob.animation_data.action):
            if bpy.data.user_map(subset={ob}).get(ob):continue
            ob.use_fake_user=False
            bpy.data.objects.remove(ob,do_unlink=False)
    del owner[key]
    restore(dst,info)
    owner.update_tag()

def map_keys(fc,track):
    keys=fc.keyframe_points
    keys.clear()
    keys.add(len(track.keyframe_points))
    for k,p in zip(keys,track.keyframe_points):
        data=p if isinstance(p,tuple) else key_data(p)
        write_key(k,data,data[0][0])
    fc.extrapolation=track.extrapolation
    fc.update()

def install(scene,dst,info,expr,variables,samples):
    owner,path,i=dst
    key=PREFIX+uuid.uuid4().hex[:16]
    if info.get('proxy'):path=DELTA[path]
    fc=owner.driver_add(path,array_index(*dst))
    dr=fc.driver
    dr.type='SCRIPTED'
    owner[key]=json.dumps(info,ensure_ascii=False)
    addvar(dr,key,scene,'render.fps')
    for name,obj,rna in variables:addvar(dr,name,obj,rna)
    for j,(clock,track) in enumerate(samples):
        # A dedicated transform dependency guarantees evaluation order even with
        # parallel animation evaluation. The sampler never joins a scene collection.
        ob=bpy.data.objects.new('.PM Sample '+key[4:]+' '+str(j),None)
        ob.use_fake_user=True
        ob['_pm_sampler']=key
        helper=ob.driver_add('location',0)
        addvar(dr,'k'+str(j),ob,'location[0]')
        helper.driver.type='SCRIPTED'
        for vn,obj,rna in variables:
            if re.search(r'\b'+vn+r'\b',clock):addvar(helper.driver,vn,obj,rna)
        helper.driver.expression=clock
        if not helper.driver.is_simple_expression:raise ValueError('时间采样公式超出原生驱动范围')
        map_keys(helper,track)
        ob.update_tag()
    dr.expression=expr
    if not dr.is_simple_expression or dr.expression!=expr:raise ValueError('表达式超出 Blender 原生驱动范围')
    owner.update_tag()

def prepare(scene,token,source,target=None):
    outputs=endpoint(scene,token,True)
    inputs=endpoint(scene,target) if target else []
    if len(inputs)>1 and len(outputs)==1:inputs=[inputs[min(outputs[0][2],len(inputs)-1)]]
    if len(inputs)>1 and len(inputs)!=len(outputs):raise ValueError('维度不一致，请拖到具体数值')
    jobs=[]
    for j,dst in enumerate(outputs):
        prev=metadata(driver(*dst))
        base=read(*dst) if prev.get('proxy') else prev.get('base',read(*dst))
        offset=not target and available_delta(dst) and relative(source,dst[1],dst[2])
        compiler=Compiler(scene,token,dst,neutral(dst[1]) if offset else base)
        if offset:compiler.track=None
        if target:
            src=inputs[j if len(inputs)>1 else 0]
            expr=compiler.reference(src)+'/'+num(compiler.unit)
        else:expr=compiler.compile(source)
        variables=[('v'+str(n),s[0],refpath(*s)) for n,s in enumerate(compiler.inputs)]
        if len(compiler.samples)>16:raise ValueError('采样数量超出范围')
        info=dict(base=base,samples=[[c.data_path,c.array_index] for _,c in compiler.samples],vector=len(outputs)>1 and len(inputs)>1,source='link' if target else source,link=bool(target),label=target[0] if target else '')
        if offset:info['proxy']=dst[1]
        jobs.append((dst,info,expr,variables,compiler.samples))
    return jobs

def apply(scene,token,source='',target=None,clear=False):
    jobs=[] if clear else prepare(scene,token,source,target)
    outputs=endpoint(scene,token,True)
    # Use native driver snapshots for rollback. No user action curves are moved.
    saved=[]
    for dst in outputs:
        fc=driver(*dst)
        if not fc:continue
        info=metadata(fc)
        variables=[(v.name,v.targets[0].id,v.targets[0].data_path) for v in fc.driver.variables if re.fullmatch('v[0-9]+',v.name)]
        samples=[]
        for j in range(32):
            helper=sampler(fc,j)
            if not helper:break
            samples.append((helper.driver.expression,Snapshot(helper)))
        saved.append((dst,info,fc.driver.expression,variables,samples))
    revert=None
    try:
        for dst in outputs:remove(dst)
        for job in jobs:install(scene,*job)
        if jobs and token[1]=='color' and token[2] in (-1,3):revert=opacity(scene.objects[token[0]])
        scene.frame_set(scene.frame_current,subframe=scene.frame_subframe)
        if any(not driver(*dst).driver.is_valid for dst in outputs if jobs):raise ValueError('表达式求值失败，请检查来源和数值')
    except Exception:
        if revert:revert()
        for dst in outputs:remove(dst)
        for job in saved:install(scene,*job)
        scene.frame_set(scene.frame_current,subframe=scene.frame_subframe)
        raise

class Snapshot:
    def __init__(self,track):
        self.extrapolation=track.extrapolation
        self.keyframe_points=[key_data(p) for p in track.keyframe_points]

def state(owner,path,axis):
    ad=owner.animation_data
    if not ad:return None
    for fc in ad.drivers:
        if fc.data_path in (path,DELTA.get(path)) and (axis<0 or fc.array_index==axis) and tag(fc):
            if metadata(fc).get('proxy',fc.data_path)==path:return fc

def label(fc):
    data=metadata(fc)
    if data.get('link'):
        v=fc.driver.variables.get('v0')
        if v:
            t=v.targets[0]
            if not t.id:return '来源丢失'
            match=re.fullmatch(r'(location|scale|rotation_euler)\[(\d)\]',t.data_path)
            axis=' · '+'XYZ'[int(match[2])] if match and int(match[2])<3 and not data.get('vector') else ''
            return t.id.name+axis
    value=data.get('source','')
    for k,n,v in PRESETS:
        if value==v:return n
    for n,p,i,v in MOTIONS.values():
        if value==v:return n
    return value if len(value)<=8 else '表达式'

def row(hit):
    if not hit:return
    if hit[0] in ('group','channel','channel_detail','expr','key_button','channel_key','insert','property_space','channel_value','value'):
        return tuple(hit[1:4]) if len(hit)>=4 else (*hit[1:3],-1)

PRESETS=[
 ('CUSTOM','自定义','value'),
 ('WIGGLE','随机摆动','wiggle(2, 0.5)'),
 ('WAVE','正弦起伏','value + Math.sin(time * Math.PI * 2) * 0.5'),
 ('SPIN','持续旋转','value + time * 90'),
 ('PULSE','呼吸缩放','value * (1 + 0.1 * Math.sin(time * 3))'),
 ('ORBIT','三维环绕','value + [2*cos(time), 2*sin(time), 0.4*sin(2*time)]'),
 ('FLOAT','上下浮动','value + [0, 0, 0.5*sin(time * 3)]'),
 ('BOUNCE','弹跳衰减','value + abs(sin(time * 8)) * exp(-time * 0.6) * 2'),
 ('EASE','缓入缓出','value + ease(time, 0, 2, 0, 3)'),
 ('STEPS','定格抽帧','valueAtTime(floor(time*8)/8)'),
 ('DELAY','延迟 5 帧','valueAtTime(time - framesToTime(5))'),
 ('LOOP','循环播放','loopOut("cycle")'),
 ('PING','往返循环','loopOut("pingpong")'),
 ('OFFSET','递增循环','loopOut("offset")'),
 ('FLASH','闪烁','linear(sin(time*6), -1, 1, 20, 100)')]
def preset_change(self,ctx):
    if self.preset!='CUSTOM':self.formula=next(v for k,n,v in PRESETS if k==self.preset)

def redraw(ctx):
    for a in ctx.screen.areas:a.tag_redraw()

def toggle_enabled(ctx,token):
    # Resolve all axes and validate ownership before touching any driver.
    # A merged row can have an expression on just one of its axes.
    outputs=endpoint(ctx.scene,token,True)
    targets=[(dst,fc,metadata(fc)) for dst in outputs if (fc:=driver(*dst)) and tag(fc)]
    if not targets:return None
    mute=any(not fc.mute for _,fc,_ in targets)
    for dst,fc,info in targets:
        if fc.mute==mute:continue
        fc.mute=mute
        if mute:restore(dst,info)
        dst[0].update_tag()
    ctx.scene.frame_set(ctx.scene.frame_current,subframe=ctx.scene.frame_subframe)
    bpy.ops.ed.undo_push(message='PotatoKey · 表达式开关')
    redraw(ctx)
    return mute

class PM_OT_expression(bpy.types.Operator):
    bl_idname='pm.expression'
    bl_label='属性表达式'
    bl_options={'UNDO','INTERNAL'}
    token:StringProperty(options={'SKIP_SAVE'})
    target:StringProperty(options={'SKIP_SAVE'})
    formula:StringProperty(name='表达式',default='value',options={'SKIP_SAVE'})
    clear:BoolProperty(name='解除',options={'SKIP_SAVE'})
    upgrade:BoolProperty(options={'SKIP_SAVE'})
    preset:EnumProperty(name='预设',items=[(k,n,v) for k,n,v in PRESETS],update=preset_change,options={'SKIP_SAVE'})
    def invoke(self,ctx,event):
        if self.clear or self.target or self.upgrade:return self.execute(ctx)
        try:
            tok=json.loads(self.token)
            outputs=endpoint(ctx.scene,tok,True)
            current=[metadata(driver(*dst)).get('source') for dst in outputs]
            if len(outputs)>1 and sum(bool(x) for x in current)==1:
                j=next(i for i,v in enumerate(current) if v)
                tok[2]=outputs[j][2]
                self.token=json.dumps(tok)
                current=[current[j]]
            if current[0] and all(v==current[0] for v in current):self.formula=current[0]
            elif any(current):raise ValueError('各轴表达式不同，请右键对应轴的数字单独编辑')
            self.title=tok[0]+'   /   '+next((n for p,n,_ in props(ctx.scene.objects[tok[0]]) if p==tok[1]),tok[1].split(':')[-1])
            if tok[2]>=0 and tok[1] in ('location','scale','rotation_euler'):self.title+='  '+'XYZ'[tok[2]]
        except Exception as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}
        from . import runner,Editor
        if not runner:return {'CANCELLED'}
        if runner.mode:runner.command(ctx,'mode0')
        label=self.title.split('   /   ')[-1]
        if tok[1].startswith('@'):
            from . import describe_channel
            ob=ctx.scene.objects[tok[0]]
            label=describe_channel(ob,next(c for c in animated(ob) if (c.data_path,c.array_index)==tuple(tok[1:])))[0]
        if not any(current) and tok[2]==-1:
            self.formula={'location':'transform.position','scale':'transform.scale','rotation_euler':'transform.rotation','color':'transform.opacity'}.get(tok[1],'value')
        runner.editor=Editor(tok,label,self.formula)
        runner.editors[runner.editor.token]=runner.editor
        runner.area.tag_redraw()
        return {'CANCELLED'}
    def execute(self,ctx):
        try:
            if self.upgrade:
                dst=endpoint(ctx.scene,json.loads(self.token),True)
                if upgrade_source(dst)!=self.formula:raise ValueError('表达式或增量通道已更改')
            apply(ctx.scene,json.loads(self.token),self.formula if not self.target else '',
                  json.loads(self.target) if self.target else None,self.clear)
            redraw(ctx)
            return {'FINISHED'}
        except Exception as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}

def upgrade_source(outputs):
    # Existing files stay untouched until the user explicitly upgrades.
    active=[driver(*dst) for dst in outputs]
    if not all(active) or any(c.mute for c in active):return None
    sources={metadata(c).get('source') for c in active}
    if len(sources)!=1 or not any(c.data_path==dst[1] for c,dst in zip(active,outputs)):return None
    source=sources.pop()
    try:
        if source and all(available_delta(dst) and relative(source,dst[1],dst[2]) for dst in outputs):return source
    except (ValueError,TypeError,IndexError):pass

def menu(layout,token):
    layout.operator_context='INVOKE_DEFAULT'
    layout.operator('pm.expression',text='编辑表达式',icon='DRIVER').token=json.dumps(token)
    try:outputs=endpoint(bpy.context.scene,token)
    except Exception:return
    if any(tag(driver(*d)) for d in outputs):
        bound=[dst for dst in outputs if tag(driver(*dst))]
        source=upgrade_source(bound)
        if source and len(bound) in (1,len(outputs)):
            op=layout.operator('pm.expression',text='保留效果并解锁变换',icon='UNLOCKED')
            op.token=json.dumps((*token[:2],bound[0][2] if len(bound)==1 else token[2]))
            op.formula=source
            op.upgrade=True
        op=layout.operator('pm.expression',text='解除绑定 / 移除表达式',icon='UNLINKED')
        op.token=json.dumps(token)
        op.clear=True
    layout.separator()

SPIRAL=tuple(((2.6+j*.077)*math.cos(j*.157-1),(2.6+j*.077)*math.sin(j*.157-1)) for j in range(49))

MOTIONS={
    'FLOAT':('上下浮动','location',2,'value + 0.5*sin(time*3)'),
    'ORBIT':('三维环绕','location',-1,'value + [2*cos(time), 2*sin(time), 0.4*sin(2*time)]'),
    'WIGGLE':('位置抖动','location',-1,'wiggle(2, 0.15)'),
    'BOUNCE':('弹跳衰减','location',2,'value + abs(sin(time*8))*exp(-time*0.6)*2'),
    'PULSE':('呼吸缩放','scale',-1,'value * (1+0.1*sin(3*time))'),
    'SWING':('左右摆动','rotation_euler',1,'value + 20*sin(time*2)'),
    'SPIN':('持续自转','rotation_euler',2,'value + time*90'),
    'FLASH':('透明度闪烁','color',3,'linear(sin(time*6), -1, 1, 20, 100)')}
MODS={'ARRAY':('重复排列',dict(count=5,relative_offset_displace=(1.2,0,0))),
      'BEVEL':('圆角',dict(width=.08,segments=4)),
      'SOLIDIFY':('挤出厚度',dict(thickness=.12)),
      'WIREFRAME':('线框',dict(thickness=.025)),
      'SIMPLE_DEFORM':('扭曲',dict(deform_method='TWIST',deform_axis='Z',angle=1.57)),
      'WAVE':('波浪',dict(height=.25,width=1.5,speed=.2))}
class PM_OT_add_effect(bpy.types.Operator):
    bl_idname='pm.add_effect'
    bl_label='添加三维效果'
    bl_options={'UNDO','INTERNAL'}
    layer:StringProperty(options={'SKIP_SAVE'})
    kind:StringProperty(options={'SKIP_SAVE'})
    def execute(self,ctx):
        obj=ctx.scene.objects.get(self.layer)
        if not obj or obj.pm_lock or not obj.is_editable:return {'CANCELLED'}
        try:
            if self.kind in MOTIONS:
                _,p,i,v=MOTIONS[self.kind]
                token=(obj.name,p,i)
                if any(driver(*dst) for dst in endpoint(ctx.scene,token,True)):
                    raise ValueError('该属性已有绑定或表达式，请在原属性上编辑')
                apply(ctx.scene,token,v)
            elif self.kind=='SLIDER':
                name='滑块'
                j=1
                while name in obj:
                    j+=1
                    name='滑块 '+str(j)
                obj[name]=1.0
                obj.id_properties_ui(name).update(soft_min=0.,soft_max=10.,description='PotatoKey · effect("'+name+'")')
                self.report({'INFO'},'对象自定义属性 · effect("'+name+'")')
            elif self.kind in MODS and obj.type=='MESH':
                label,params=MODS[self.kind]
                mod=obj.modifiers.new('PM · '+label,self.kind)
                try:
                    for k,v in params.items():setattr(mod,k,v)
                except Exception:
                    obj.modifiers.remove(mod)
                    raise
            else:return {'CANCELLED'}
            redraw(ctx)
            return {'FINISHED'}
        except Exception as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}

def effect_item(layout,ob,key,label,icon):
    op=layout.operator('pm.add_effect',text=label,icon=icon)
    op.layer,op.kind=ob.name,key

def motion_menu(root,ob,full_lights):
    paths={path for _,path,_,_ in layer_props(ob,animated(ob),full_lights)}
    items=[(key,label) for key,(label,path,_,_) in MOTIONS.items() if path in paths]
    if not items:return
    menu=root.submenu('表达式')
    for key,label in items:
        effect_item(menu,ob,key,label,'DRIVER')

def sync_samples(owner):
    """Refresh native time remaps on panel edits, never scan the scene on playback."""
    ad=owner.animation_data
    if not ad or not ad.action or not ad.drivers:return
    tracks=None
    for fc in ad.drivers:
        key=tag(fc)
        if not key:continue
        for j,pair in enumerate(metadata(fc).get('samples',())):
            if tracks is None:tracks={(c.data_path,c.array_index):c for c in curves(owner)}
            source=tracks.get(tuple(pair))
            dest=sampler(fc,j)
            if not source or not dest or not source.keyframe_points:continue
            if dest.id_data.library or not dest.id_data.is_editable:continue
            if (len(source.keyframe_points)==len(dest.keyframe_points) and source.extrapolation==dest.extrapolation
                and all(key_data(p)[:3]==key_data(q)[:3] and p.interpolation==q.interpolation
                        for p,q in zip(source.keyframe_points,dest.keyframe_points))):continue
            map_keys(dest,source)
            dest.id_data.update_tag()
            owner.update_tag()

