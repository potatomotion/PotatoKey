"""The part of the After Effects expression language text selectors use, as nodes.

The script is compiled once; nothing is evaluated while playing. Anything that
has no node counterpart raises ValueError with a readable reason.
"""
import math, re

DEFAULT='selectorValue * textIndex/textTotal'
TOKEN=re.compile(r'\s+|//[^\n]*|/\*.*?\*/|(?P<num>0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|(?P<name>[A-Za-z_$][\w$]*)|(?P<text>"[^"\n]*"|\'[^\'\n]*\')'
    r'|(?P<op>===|!==|==|!=|<=|>=|&&|\|\||\+=|-=|\*=|/=|%=|\*\*|\+\+|--|[-+*/%<>!=?:;,.()\[\]{}])',re.S)


def tokens(code):
    out,at,line=[],0,False
    while at<len(code):
        m=TOKEN.match(code,at)
        if not m:raise ValueError('看不懂的符号：'+code[at])
        at=m.end()
        if m.lastgroup:
            out.append((m.lastgroup,m.group(),line))
            line=False
        elif '\n' in m.group():line=True
    out.append(('end','',True))
    return out


class Reader:
    """Precedence climbing into plain tuples."""
    LEVELS=(('||',),('&&',),('==','!=','===','!=='),('<','>','<=','>='),('+','-'),('*','/','%'))
    def __init__(self,code):
        self.t=tokens(code)
        self.i=0
    @property
    def now(self):return self.t[self.i]
    def take(self):
        self.i+=1
        return self.t[self.i-1]
    def sees(self,*ops):return self.now[0] in ('op','name') and self.now[1] in ops
    def eat(self,op):
        if self.sees(op):return self.take()
    def need(self,op):
        if not self.eat(op):raise ValueError('这里应该是 '+op+(('，实际是 '+self.now[1]) if self.now[1] else '，表达式不完整'))
    def end(self):
        if self.eat(';'):return
        if self.sees('}') or self.now[0]=='end' or self.now[2]:return
        raise ValueError('这里少了分号：'+self.now[1])
    def program(self):
        out=[]
        while self.now[0]!='end':out.append(self.statement())
        return out
    def block(self):
        if self.eat('{'):
            out=[]
            while not self.eat('}'):
                if self.now[0]=='end':raise ValueError('大括号没有收尾')
                out.append(self.statement())
            return out
        return [self.statement()]
    def statement(self):
        if self.eat(';'):return ('empty',)
        if self.sees('{'):return ('block',self.block())
        if self.sees('if'):
            self.take();self.need('(')
            test=self.expr();self.need(')')
            yes=self.block()
            return ('if',test,yes,self.block() if self.eat('else') else [])
        if self.sees('var','let','const'):
            self.take()
            out=[]
            while True:
                name=self.take()
                if name[0]!='name':raise ValueError('变量名不对：'+name[1])
                out.append(('set',name[1],self.expr() if self.eat('=') else ('num',0.)))
                if not self.eat(','):break
            self.end()
            return ('vars',out)
        if self.sees('for','while','do','function','return','try','switch'):raise ValueError('不支持 '+self.now[1])
        if self.now[0]=='text':          # "use strict" and similar
            self.take();self.end()
            return ('empty',)
        e=self.expr()
        for op in ('=','+=','-=','*=','/=','%='):
            if self.sees(op):
                self.take()
                if e[0]!='name':raise ValueError('只能给变量赋值')
                v=self.expr()
                self.end()
                return ('set',e[1],v if op=='=' else ('two',op[0],e,v))
        for op in ('++','--'):
            if self.sees(op):
                self.take();self.end()
                return ('set',e[1],('two',op[0],e,('num',1.)))
        self.end()
        return ('value',e)
    def expr(self):
        a=self.level(0)
        if self.eat('?'):
            yes=self.expr();self.need(':')
            return ('pick',a,yes,self.expr())
        return a
    def level(self,n):
        if n==len(self.LEVELS):return self.unary()
        a=self.level(n+1)
        while self.sees(*self.LEVELS[n]):
            op=self.take()[1]
            a=('two',op,a,self.level(n+1))
        return a
    def unary(self):
        if self.eat('-'):return ('neg',self.unary())
        if self.eat('+'):return self.unary()
        if self.eat('!'):return ('not',self.unary())
        a=self.after(self.atom())
        if self.eat('**'):return ('two','**',a,self.unary())
        return a
    def atom(self):
        kind,s,_=self.take()
        if kind=='num':return ('num',float(int(s,16)) if s[:2] in ('0x','0X') else float(s))
        if kind=='name':return ('name',s)
        if kind=='text':return ('text',s[1:-1])
        if s=='(':
            e=self.expr();self.need(')')
            return e
        if s=='[':
            out=[]
            while not self.eat(']'):
                out.append(self.expr())
                if not self.eat(','):
                    self.need(']')
                    break
            return ('list',out)
        raise ValueError('这里不完整' if kind=='end' else '看不懂的写法：'+s)
    def after(self,a):
        while True:
            if self.eat('.'):
                name=self.take()
                a=('dot',a,name[1])
            elif self.eat('['):
                a=('item',a,self.expr());self.need(']')
            elif self.eat('('):
                args=[]
                while not self.eat(')'):
                    args.append(self.expr())
                    if not self.eat(','):
                        self.need(')')
                        break
                a=('call',a,args)
            else:return a


ONE={'sin':'SINE','cos':'COSINE','tan':'TANGENT','asin':'ARCSINE','acos':'ARCCOSINE','atan':'ARCTANGENT','exp':'EXPONENT','sqrt':'SQRT','abs':'ABSOLUTE',
     'floor':'FLOOR','ceil':'CEIL','sign':'SIGN','sinh':'SINH','cosh':'COSH','tanh':'TANH','trunc':'TRUNC'}
FOLDS={'SINE':math.sin,'COSINE':math.cos,'TANGENT':math.tan,'ARCSINE':math.asin,'ARCCOSINE':math.acos,'ARCTANGENT':math.atan,'EXPONENT':math.exp,'SQRT':math.sqrt,
       'ABSOLUTE':abs,'FLOOR':math.floor,'CEIL':math.ceil,'SIGN':lambda a:float((a>0)-(a<0)),'SINH':math.sinh,'COSH':math.cosh,'TANH':math.tanh,'TRUNC':math.trunc,
       'POWER':lambda a,b:a**b,'MODULO':math.fmod,'ARCTAN2':math.atan2,'LOGARITHM':math.log}


class Compiler:
    def __init__(self,g,names):
        self.g=g
        self.known=names
        self.seed=0
        self.steady=False
        self.rolls=0

    # ---- one operation on numbers, constants stay constants
    def op(self,name,*v):
        if name in FOLDS and not any(hasattr(x,'node') for x in v):
            try:return float(FOLDS[name](*v))
            except (ValueError,ZeroDivisionError,OverflowError):return 0.
        return self.g.math(name,*v)
    def each(self,f,*v):
        size=max((len(x) for x in v if isinstance(x,list)),default=0)
        if not size:return f(*v)
        return [f(*((x[i] if i<len(x) else 0.) if isinstance(x,list) else x for x in v)) for i in range(size)]
    def number(self,v):
        if isinstance(v,list):
            if len(v)==1 or isinstance(v,Loose):return v[0]
            raise ValueError('这里需要一个数，不能是数组')
        if isinstance(v,(str,type(None))):raise ValueError('这里需要一个数')
        return v
    def flip(self,v):return self.g.sub(1.,v)
    def truth(self,v):
        v=self.number(v)
        if not hasattr(v,'node'):return float(bool(v))
        return self.flip(self.g.math('COMPARE',v,0.,1e-9))
    def same(self,a,b):
        if not hasattr(a,'node') and not hasattr(b,'node'):return float(abs(a-b)<1e-6)
        return self.g.math('COMPARE',a,b,1e-5)
    def pick(self,test,yes,no):
        if yes is None or no is None:return yes if no is None else no
        if not hasattr(test,'node'):return yes if test else no
        return self.each(lambda a,b:self.g.switch(test,b,a),yes,no)
    def two(self,op,a,b):
        g=self.g
        if op=='+':return self.each(g.add,a,b)
        if op=='-':return self.each(g.sub,a,b)
        if op=='*':return self.each(g.mul,a,b)
        if op=='/':return self.each(g.div,a,b)
        if op=='%':return self.each(lambda x,y:self.op('MODULO',x,y),a,b)
        if op=='**':return self.each(lambda x,y:self.op('POWER',x,y),a,b)
        a,b=self.number(a),self.number(b)
        if op=='<':return g.less(a,b)
        if op=='>':return g.more(a,b)
        if op=='<=':return self.flip(g.more(a,b))
        if op=='>=':return self.flip(g.less(a,b))
        if op in ('==','==='):return self.same(a,b)
        if op in ('!=','!=='):return self.flip(self.same(a,b))
        if op=='&&':return g.min(self.truth(a),self.truth(b))
        return g.max(self.truth(a),self.truth(b))

    # ---- expressions
    def ev(self,e,env):
        kind=e[0]
        if kind=='num':return e[1]
        if kind=='text':return e[1]
        if kind=='name':
            if e[1] in env:return env[e[1]]
            if e[1] in ('true','false'):return float(e[1]=='true')
            raise ValueError('没有这个变量：'+e[1])
        if kind=='neg':return self.each(lambda a:self.g.mul(a,-1.) if hasattr(a,'node') else -a,self.ev(e[1],env))
        if kind=='not':return self.flip(self.truth(self.ev(e[1],env)))
        if kind=='list':return [self.number(self.ev(x,env)) for x in e[1]]
        if kind=='pick':
            return self.pick(self.truth(self.ev(e[1],env)),self.ev(e[2],env),self.ev(e[3],env))
        if kind=='two':return self.two(e[1],self.ev(e[2],env),self.ev(e[3],env))
        if kind=='item':
            box,at=self.ev(e[1],env),self.ev(e[2],env)
            if hasattr(at,'node'):raise ValueError('数组下标要写死的数字')
            if not isinstance(box,list):
                if at==0:return box
                raise ValueError('这个值不是数组')
            if not 0<=int(at)<len(box):raise ValueError('数组下标超出范围')
            return box[int(at)]
        if kind=='dot':return self.dot(e,env)
        if kind=='call':return self.call(e[1],[self.ev(x,env) for x in e[2]],env)
        raise ValueError('不支持的写法')
    def dot(self,e,env):
        path=self.path(e)
        if path=='Math.PI':return math.pi
        if path=='Math.E':return math.e
        if path in ('Math.SQRT2','Math.LN2','Math.LN10'):return {'Math.SQRT2':math.sqrt(2),'Math.LN2':math.log(2),'Math.LN10':math.log(10)}[path]
        if path.startswith('thisLayer.'):return self.ev(('name',path[10:]),env)
        if path in self.known:return self.known[path]
        if e[2]=='length' and isinstance(v:=self.ev(e[1],env),list):return float(len(v))
        raise ValueError('取不到 '+path)
    def path(self,e):
        if e[0]=='name':return e[1]
        if e[0]=='dot':return self.path(e[1])+'.'+e[2]
        return '…'
    def call(self,target,args,env):
        name=self.path(target)
        short=name[5:] if name.startswith('Math.') else name
        g=self.g
        n=len(args)
        def want(*counts):
            if n not in counts:raise ValueError(name+'() 的参数个数不对')
        if short in ONE:
            want(1)
            return self.op(ONE[short],self.number(args[0]))
        if short=='round':
            want(1)
            return g.round(self.number(args[0]))
        if short=='pow':
            want(2)
            return self.op('POWER',*map(self.number,args))
        if short=='atan2':
            want(2)
            return self.op('ARCTAN2',*map(self.number,args))
        if short=='log':
            want(1)
            return self.op('LOGARITHM',self.number(args[0]),math.e)
        if short in ('min','max'):
            out=self.number(args[0])
            for a in args[1:]:out=getattr(g,short)(out,self.number(a))
            return out
        if short=='clamp':
            want(3)
            low,high=g.min(args[1],args[2]),g.max(args[1],args[2])
            return self.each(lambda v:g.min(g.max(v,low),high),args[0])
        if short in ('linear','ease','easeIn','easeOut'):
            want(3,5)
            t=self.number(args[0])
            if n==3:a,b,lo,hi=args[1],args[2],0.,1.
            else:lo,hi,a,b=args[1:]
            f=g.clamp(g.div(g.sub(t,lo),g.sub(hi,lo)))
            if short!='linear':
                if short=='easeIn':f=g.mul(g.mul(f,f),g.sub(1.5,g.mul(f,.5))) if hasattr(f,'node') else f*f*(1.5-.5*f)
                elif short=='easeOut':
                    r=g.sub(1.,f)
                    f=g.sub(1.,g.mul(g.mul(r,r),g.sub(1.5,g.mul(r,.5))))
                else:f=g.mul(g.mul(f,f),g.sub(3.,g.mul(f,2.)))
            return self.each(lambda x,y:g.lerp(x,y,f),a,b)
        if short=='degreesToRadians':return self.each(lambda v:g.mul(v,math.pi/180),args[0])
        if short=='radiansToDegrees':return self.each(lambda v:g.mul(v,180/math.pi),args[0])
        if short in ('add','sub','mul','div'):
            want(2)
            return self.two({'add':'+','sub':'-','mul':'*','div':'/'}[short],*args)
        if short=='length':
            want(1,2)
            v=args[0] if n==1 else self.two('-',*args)
            total=0.
            for x in v if isinstance(v,list) else [v]:total=g.add(total,g.mul(x,x))
            return self.op('SQRT',total)
        if short=='seedRandom':
            want(1,2)
            self.seed=self.number(args[0])
            self.steady=n==2 and not hasattr(args[1],'node') and bool(args[1])
            return 0.
        if short=='random':
            want(0,1,2)
            self.rolls+=1
            ident=g.add(self.known['textIndex'],1009.*self.rolls)
            if not self.steady:ident=g.add(ident,g.mul(g.round(g.mul(self.known['time'],self.known['fps'])),6151.))
            low,high=(0.,1.) if n==0 else (0.,args[0]) if n==1 else args
            f=g.random('FLOAT',ident,self.seed if hasattr(self.seed,'node') else int(self.seed))
            return self.each(lambda a,b:g.lerp(a,b,f),low,high)
        if short=='wiggle':
            want(2,3,4,5)
            t=g.mul(self.known['time'],self.number(args[0]))
            base=self.op('FLOOR',t)
            f=g.sub(t,base)
            f=g.mul(g.mul(f,f),g.sub(3.,g.mul(f,2.)))
            roll=lambda k:g.random('FLOAT',g.add(base,k),self.seed if hasattr(self.seed,'node') else int(self.seed),-1.,1.)
            shake=g.mul(g.lerp(roll(0.),roll(1.),f),self.number(args[1]))
            return self.each(lambda v:g.add(v,shake),env['value'])
        if short in ('timeToFrames','framesToTime') and n<=1:
            v=self.number(args[0]) if n else self.known['time']
            return g.mul(v,self.known['fps'] if short=='timeToFrames' else 1/self.known['fps'])
        raise ValueError('不支持 '+name+'()')

    # ---- statements. The value of the last expression is the answer.
    def run(self,lines,env,answer=None):
        for s in lines:
            kind=s[0]
            if kind=='value':answer=self.ev(s[1],env)
            elif kind=='set':answer=env[s[1]]=self.ev(s[2],env)
            elif kind=='vars':
                for _,name,v in s[1]:env[name]=self.ev(v,env)
            elif kind=='block':answer=self.run(s[1],env,answer)
            elif kind=='if':
                test=self.truth(self.ev(s[1],env))
                yes,no=dict(env),dict(env)
                a,b=self.run(s[2],yes,answer),self.run(s[3],no,answer)
                answer=a if a is b else self.pick(test,a,b)
                for name in {*yes,*no}:
                    u,v=yes.get(name),no.get(name)
                    env[name]=u if u is v else self.pick(test,u,v)
        return answer


def compile_(g,code,names):
    """The answer in percent: a number, or a list with up to three."""
    env={'inPoint':0.,'outPoint':1e4,'startTime':0.,'index':1.,'value':names['selectorValue'],**names}
    known={'thisComp.frameDuration':1/env.get('fps',24.),'fps':24.,**env}
    out=Compiler(g,known).run(Reader(code).program(),env)
    if out is None or isinstance(out,str):raise ValueError('表达式没有算出数值')
    return out


def nodes(g,code,names):
    """The answer as one vector field."""
    names=dict(names)
    v=names['selectorValue']
    if hasattr(v,'node'):
        v=list(g.xyz(v))
    else:v=list(v)
    # Older AE scripts treat it as a number, which is its first axis.
    names['selectorValue']=Loose(v)
    out=compile_(g,code,names)
    if not isinstance(out,list):return g.vec(out,out,out)
    out=(out+[0.,0.,0.])[:3] if len(out)>1 else out*3
    return g.vec(*out)


class Loose(list):
    """selectorValue: an array that also works where a number is expected."""


def problem(code):
    """Why a script cannot run here, or an empty string."""
    try:compile_(Dry(),code,dict(textIndex=1.,textTotal=8.,selectorValue=Loose([100.]*3),time=0.,fps=30.))
    except (ValueError,RecursionError) as e:return str(e) or '写法不支持'
    return ''


class Dry:
    """Stands in for the node graph while only the wording is checked."""
    def math(self,op,a,b=0.,c=0.):return 0.
    def add(self,a,b):return a+b
    def sub(self,a,b):return a-b
    def mul(self,a,b):return a*b
    def div(self,a,b):return a/b if b else 0.
    def min(self,a,b):return min(a,b)
    def max(self,a,b):return max(a,b)
    def clamp(self,a,low=0.,high=1.):return min(max(a,low),high)
    def lerp(self,a,b,t):return a+(b-a)*t
    def less(self,a,b):return float(a<b)
    def more(self,a,b):return float(a>b)
    def round(self,a):return float(math.floor(a+.5))
    def switch(self,when,no,yes):return yes if when else no
    def random(self,kind,ident,seed,low=0.,high=1.):return low
