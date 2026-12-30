"""The kerning a font asks for between two letters. Blender's own text ignores it, AE uses it by default."""
import functools, os, struct

def _u16(b,at):return struct.unpack_from('>H',b,at)[0]
def _s16(b,at):return struct.unpack_from('>h',b,at)[0]
def _u32(b,at):return struct.unpack_from('>I',b,at)[0]

def _cmap(b):
    """A function from a character to its glyph number."""
    best=None
    for i in range(_u16(b,2)):
        plat,enc,at=struct.unpack_from('>HHI',b,4+8*i)
        kind=_u16(b,at)
        rank=(plat,enc) in ((3,10),(0,4),(0,6)) and kind==12 and 3 or (plat==3 and enc==1 or plat==0) and kind==4 and 2 or 0
        if rank and (not best or rank>best[0]):best=rank,at,kind
    if not best:return lambda ch:0
    _,at,kind=best
    if kind==12:
        rows=[struct.unpack_from('>3I',b,at+16+12*i) for i in range(_u32(b,at+12))]
        def find(ch):
            c=ord(ch)
            lo,hi=0,len(rows)
            while lo<hi:
                mid=(lo+hi)//2
                if rows[mid][1]<c:lo=mid+1
                else:hi=mid
            return rows[lo][2]+c-rows[lo][0] if lo<len(rows) and rows[lo][0]<=c else 0
        return find
    n=_u16(b,at+6)//2
    ends=at+14
    starts,deltas,ranges=ends+2*n+2,ends+4*n+2,ends+6*n+2
    def find(ch):
        c=ord(ch)
        if c>0xffff:return 0
        for i in range(n):
            if _u16(b,ends+2*i)<c:continue
            start=_u16(b,starts+2*i)
            if start>c:return 0
            delta,shift=_u16(b,deltas+2*i),_u16(b,ranges+2*i)
            if not shift:return (c+delta)&0xffff
            g=_u16(b,ranges+2*i+shift+2*(c-start))
            return (g+delta)&0xffff if g else 0
        return 0
    return find

def _cover(b,at,glyph):
    """The place of a glyph in a coverage table."""
    n=_u16(b,at+2)
    if _u16(b,at)==1:
        for i in range(n):
            if _u16(b,at+4+2*i)==glyph:return i
        return -1
    for i in range(n):
        a,z,first=struct.unpack_from('>3H',b,at+4+6*i)
        if a<=glyph<=z:return first+glyph-a
    return -1

def _class(b,at,glyph):
    if _u16(b,at)==1:
        first,n=_u16(b,at+2),_u16(b,at+4)
        return _u16(b,at+6+2*(glyph-first)) if first<=glyph<first+n else 0
    for i in range(_u16(b,at+2)):
        a,z,kind=struct.unpack_from('>3H',b,at+4+6*i)
        if a<=glyph<=z:return kind
    return 0

def _lookups(b):
    """Where the pair tables of the 'kern' feature start, one list per lookup."""
    scripts,features,lookups=(_u16(b,4+2*i) for i in range(3))
    found={}
    for i in range(_u16(b,scripts)):
        tag=b[scripts+2+6*i:scripts+6+6*i]
        found[tag]=scripts+_u16(b,scripts+6+6*i)
    at=found.get(b'latn') or found.get(b'DFLT') or next(iter(found.values()),None)
    if at is None or not _u16(b,at):return []
    lang=at+_u16(b,at)
    picks=[]
    for i in range(_u16(b,lang+4)):
        row=features+2+6*_u16(b,lang+6+2*i)
        if b[row:row+4]!=b'kern':continue
        f=features+_u16(b,row+4)
        picks+=[_u16(b,f+4+2*k) for k in range(_u16(b,f+2))]
    out=[]
    for k in sorted(set(picks)):
        at=lookups+_u16(b,lookups+2+2*k)
        kind,subs=_u16(b,at),[at+_u16(b,at+6+2*i) for i in range(_u16(b,at+4))]
        if kind==9:
            kind=_u16(b,subs[0]+2) if subs else 0
            subs=[s+_u32(b,s+4) for s in subs]
        if kind==2:out.append(subs)
    return out

def _advance(b,at,form):
    """The horizontal advance inside a value record."""
    return _s16(b,at+2*bin(form&3).count('1')) if form&4 else 0

def _pair(b,subs,left,right):
    for at in subs:
        row=_cover(b,at+_u16(b,at+2),left)
        if row<0:continue
        one,two=_u16(b,at+4),_u16(b,at+6)
        size=2*(bin(one).count('1')+bin(two).count('1'))
        if _u16(b,at)==1:
            pairs=at+_u16(b,at+10+2*row)
            for i in range(_u16(b,pairs)):
                here=pairs+2+i*(2+size)
                if _u16(b,here)==right:return _advance(b,here+2,one)
        else:
            a,z=_class(b,at+_u16(b,at+8),left),_class(b,at+_u16(b,at+10),right)
            return _advance(b,at+16+size*(a*_u16(b,at+14)+z),one)
    return 0

def _old(b):
    """The plain 'kern' table."""
    out={}
    at=4
    for _ in range(_u16(b,2)):
        size,cover=_u16(b,at+2),_u16(b,at+4)
        if cover>>8==0 and cover&1 and not cover&6:
            for i in range(_u16(b,at+6)):
                left,right,value=struct.unpack_from('>HHh',b,at+14+6*i)
                out[left,right]=value
        at+=size
    return out

@functools.lru_cache(8)
def _font(path,stamp):
    from .text_ae import _tables
    t=_tables(path,('head','cmap','GPOS','kern'))
    em=_u16(t['head'],18)
    glyph=functools.lru_cache(4096)(_cmap(t['cmap']))
    subs=_lookups(t['GPOS']) if 'GPOS' in t else []
    flat=_old(t['kern']) if not subs and t.get('kern','')[:2]==b'\0\0' else {}
    @functools.lru_cache(8192)
    def between(a,b):
        left,right=glyph(a),glyph(b)
        if not left or not right:return 0.
        return (sum(_pair(t['GPOS'],s,left,right) for s in subs) if subs else flat.get((left,right),0))/em
    return between

def of(rule,path,text):
    """rule: {'auto': use the font's own pairs, 'for': the words the list was set on, 'set': {place: ems}}"""
    out=pairs(path if rule.get('auto') else None,text)
    if rule.get('for')==text:
        for k,v in rule.get('set',{}).items():
            if int(k)<len(out):out[int(k)]=v
    return out

def pairs(path,text):
    """The space added after each letter, in ems."""
    out=[0.]*len(text)
    if path:
        try:
            between=_font(path,os.path.getmtime(path))
            for i,(a,b) in enumerate(zip(text,text[1:])):
                if a!='\n' and b!='\n':out[i]=between(a,b)
        except (OSError,KeyError,struct.error,IndexError):pass
    return out
