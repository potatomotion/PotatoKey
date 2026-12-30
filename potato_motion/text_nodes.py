"""Small helpers that write geometry node math the way it reads on paper."""
import math

def is_socket(v):
    return hasattr(v,'node') and hasattr(v,'is_output')


class Graph:
    """Nodes of one tree. Every method returns the output socket of a new node."""
    def __init__(self,tree):
        self.tree=tree
        self.column=0
        self.made=0

    def node(self,kind,**props):
        n=self.tree.nodes.new(kind)
        for k,v in props.items():setattr(n,k,v)
        n.location=(self.made//12*190,-(self.made%12)*190)
        n.hide=False
        self.made+=1
        return n

    def feed(self,socket,value):
        if value is None:return
        if isinstance(value,str) and socket.type=='STRING' and len(value.encode())>1000:
            # A socket cuts a string after 1023 bytes, its own node does not.
            n=self.node('FunctionNodeInputString')
            n.string=value
            value=n.outputs[0]
        if is_socket(value):self.tree.links.new(value,socket)
        else:socket.default_value=value

    # ---- numbers

    def math(self,op,*values):
        if op in FOLD and not any(is_socket(v) for v in values):return FOLD[op](*values)
        n=self.node('ShaderNodeMath',operation=op)
        for s,v in zip(n.inputs,values):self.feed(s,v)
        return n.outputs[0]

    def add(self,a,b):
        if not is_socket(a) and a==0:return b
        if not is_socket(b) and b==0:return a
        return self.math('ADD',a,b)
    def sub(self,a,b):
        if not is_socket(b) and b==0:return a
        return self.math('SUBTRACT',a,b)
    def mul(self,a,b):
        for x,y in ((a,b),(b,a)):
            if not is_socket(x):
                if x==0:return 0.
                if x==1:return y
        return self.math('MULTIPLY',a,b)
    def div(self,a,b):return self.math('DIVIDE',a,b)
    def min(self,a,b):return self.math('MINIMUM',a,b)
    def max(self,a,b):return self.math('MAXIMUM',a,b)
    def clamp(self,a,low=0.,high=1.):return self.min(self.max(a,low),high)
    def madd(self,a,b,c):return self.math('MULTIPLY_ADD',a,b,c)
    def lerp(self,a,b,t):return self.add(a,self.mul(self.sub(b,a),t))
    def less(self,a,b):return self.math('LESS_THAN',a,b)
    def more(self,a,b):return self.math('GREATER_THAN',a,b)
    def round(self,a):return self.math('FLOOR',self.add(a,.5))

    def integer(self,op,*values):
        n=self.node('FunctionNodeIntegerMath',operation=op)
        for s,v in zip(n.inputs,values):self.feed(s,v)
        return n.outputs[0]

    def compare(self,op,a,b,kind='INT'):
        n=self.node('FunctionNodeCompare',data_type=kind,operation=op)
        low,high=[s for s in n.inputs if s.enabled and s.name in ('A','B')]
        self.feed(low,a)
        self.feed(high,b)
        return n.outputs[0]

    def logic(self,op,*values):
        n=self.node('FunctionNodeBooleanMath',operation=op)
        for s,v in zip(n.inputs,values):self.feed(s,v)
        return n.outputs[0]

    def switch(self,when,no,yes,kind='FLOAT'):
        n=self.node('GeometryNodeSwitch',input_type=kind)
        self.feed(n.inputs[0],when)
        self.feed(n.inputs[1],no)
        self.feed(n.inputs[2],yes)
        return n.outputs[0]

    def choose(self,index,values,kind='FLOAT'):
        n=self.node('GeometryNodeIndexSwitch',data_type=kind)
        while len(n.index_switch_items)<len(values):n.index_switch_items.new()
        self.feed(n.inputs[0],index)
        for s,v in zip(n.inputs[1:],values):self.feed(s,v)
        return n.outputs[0]

    # ---- vectors

    def xyz(self,v):
        n=self.node('ShaderNodeSeparateXYZ')
        self.feed(n.inputs[0],v)
        return tuple(n.outputs)

    def vec(self,x=0.,y=0.,z=0.):
        if not any(is_socket(v) for v in (x,y,z)):return (x,y,z)
        n=self.node('ShaderNodeCombineXYZ')
        for s,v in zip(n.inputs,(x,y,z)):self.feed(s,v)
        return n.outputs[0]

    def vmath(self,op,*values):
        n=self.node('ShaderNodeVectorMath',operation=op)
        for s,v in zip([i for i in n.inputs if i.enabled and i.name!='Scale'],values):self.feed(s,v)
        return n.outputs['Value' if op in ('LENGTH','DOT_PRODUCT','DISTANCE') else 'Vector']

    def vadd(self,a,b):
        if a is None:return b
        return self.vmath('ADD',a,b)
    def vmul(self,a,b):
        if a is None:return b
        return self.vmath('MULTIPLY',a,b)
    def vscale(self,v,s):
        n=self.node('ShaderNodeVectorMath',operation='SCALE')
        self.feed(n.inputs[0],v)
        self.feed(n.inputs['Scale'],s)
        return n.outputs['Vector']

    def matrix(self,columns):
        n=self.node('FunctionNodeCombineMatrix')
        for c,column in enumerate(columns):
            for r,v in enumerate(column):self.feed(n.inputs[c*4+r],v)
        return n.outputs[0]

    def product(self,*parts):
        out=None
        for p in parts:
            if p is None:continue
            if out is None:out=p
            else:
                n=self.node('FunctionNodeMatrixMultiply')
                self.feed(n.inputs[0],out)
                self.feed(n.inputs[1],p)
                out=n.outputs[0]
        return out

    def place(self,at=None,euler=None):
        n=self.node('FunctionNodeCombineTransform')
        self.feed(n.inputs['Translation'],at)
        if euler is not None:
            r=self.node('FunctionNodeEulerToRotation')
            self.feed(r.inputs[0],euler)
            self.feed(n.inputs['Rotation'],r.outputs[0])
        return n.outputs[0]

    # ---- fields over the characters

    def running(self,value,group=None,kind='FLOAT'):
        """(before this one, including this one, all) within a group."""
        n=self.node('GeometryNodeAccumulateField',data_type=kind,domain='POINT')
        self.feed(n.inputs[0],value)
        self.feed(n.inputs[1],group)
        return n.outputs['Trailing'],n.outputs['Leading'],n.outputs['Total']

    def extent(self,value,group=None,kind='FLOAT'):
        n=self.node('GeometryNodeFieldMinAndMax',data_type=kind,domain='POINT')
        self.feed(n.inputs[0],value)
        self.feed(n.inputs[1],group)
        return n.outputs['Min'],n.outputs['Max']

    def at(self,value,index,kind='FLOAT'):
        n=self.node('GeometryNodeFieldAtIndex',data_type=kind,domain='POINT')
        self.feed(n.inputs[0],value)
        self.feed(n.inputs[1],index)
        return n.outputs[0]

    def hold(self,geometry,fields,domain='POINT'):
        """Evaluate once and keep: fields = [(kind, value), ...]"""
        n=self.node('GeometryNodeCaptureAttribute',domain=domain)
        kinds={'FLOAT':'FLOAT','INT':'INT','BOOLEAN':'BOOLEAN','VECTOR':'VECTOR','RGBA':'RGBA','MATRIX':'MATRIX'}
        for i,(kind,_) in enumerate(fields):n.capture_items.new(kinds[kind],str(i))
        self.feed(n.inputs[0],geometry)
        ins=[s for s in n.inputs if s.name.isdigit()]
        outs=[s for s in n.outputs if s.name.isdigit()]
        for s,(_,v) in zip(ins,fields):self.feed(s,v)
        return n.outputs[0],outs

    def store(self,geometry,name,value,kind='FLOAT',domain='INSTANCE'):
        n=self.node('GeometryNodeStoreNamedAttribute',data_type=kind,domain=domain)
        self.feed(n.inputs['Geometry'],geometry)
        n.inputs['Name'].default_value=name
        self.feed(n.inputs['Value'],value)
        return n.outputs[0]

    def random(self,kind,ident,seed,low=0.,high=1.):
        n=self.node('FunctionNodeRandomValue',data_type=kind)
        want=[s for s in n.inputs if s.enabled]
        self.feed(want[0],(low,)*3 if kind=='FLOAT_VECTOR' else low)
        self.feed(want[1],(high,)*3 if kind=='FLOAT_VECTOR' else high)
        self.feed(want[2],ident)
        self.feed(want[3],seed)
        return next(s for s in n.outputs if s.enabled)


def _divide(a,b):return a/b if b else 0.
FOLD={'ADD':lambda a,b:a+b,'SUBTRACT':lambda a,b:a-b,'MULTIPLY':lambda a,b:a*b,'DIVIDE':_divide,
      'MINIMUM':min,'MAXIMUM':max,'MULTIPLY_ADD':lambda a,b,c:a*b+c,'FLOOR':math.floor,
      'LESS_THAN':lambda a,b:float(a<b),'GREATER_THAN':lambda a,b:float(a>b)}
