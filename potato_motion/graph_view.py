"""Display-space framing and input for the two PotatoKey graphs. No RNA references survive a redraw."""
import math
import time
from array import array


def curve_state(fc):
    """Read in bulk. Never keep RNA or rely on a depsgraph notification for a drag.

    Coordinates alone miss interpolation edits and corner/continuity changes.
    Unbounded modifiers and very long, mostly off-screen tracks keep the
    visible-interval sampler instead of copying an entire action.
    """
    keys=fc.keyframe_points
    count=len(keys)
    if fc.modifiers or count>4096:return None
    xy=array('f',[0.])*(2*count)
    flags=array('i',[0])*count
    scalar=array('f',[0.])*count
    parts=[fc.as_pointer(),fc.extrapolation,fc.data_path,fc.array_index]
    for attr,buf in (('co',xy),('handle_left',xy),('handle_right',xy),
                     ('interpolation',flags),('handle_left_type',flags),('handle_right_type',flags),
                     ('easing',flags),('amplitude',scalar),('period',scalar),('back',scalar)):
        keys.foreach_get(attr,buf)
        parts.append(buf.tobytes())
    return tuple(parts)


class Trace:
    """Geometry of a scalar channel or one merged speed curve, in drawing order."""
    projection=None
    strip=intervals=None
    def __init__(self):
        self.samples=[]
        self.lines=[]
        self.handles=[]
        self.extensions=[]
        self.points={}
        self.connections={}
        self.split_speeds=[]
        self.grouped_ids={}
        self.group_handles={}
        self.group_segments={}
        self.group_rates={}

    def append(self,other):
        if len(other.samples)>2:
            other.samples=[min(other.samples),max(other.samples)]
        self.samples.extend(other.samples)
        self.handles.extend(other.handles)
        self.extensions.extend(other.extensions)
        self.connections.update(other.connections)
        self.split_speeds.extend(other.split_speeds)
        self.grouped_ids.update(other.grouped_ids)
        self.group_handles.update(other.group_handles)
        self.group_segments.update(other.group_segments)
        self.group_rates.update(other.group_rates)

    def project(self,transform,project_line):
        """Only the foreground and hit tests need the clipped paths on the CPU."""
        if self.projection==transform:return
        self.projection=transform
        self.project_line=project_line
        self.segments=None
        self.zoom_bounds=None
        self.dots=None
        self.peak=None
        self.strokes=None

    def paths(self):
        if self.segments is not None:return self.segments
        self.segments=[]
        self.bold=set()
        for name,ci,j,ink,ts,vs,bold in self.lines:
            peak,parts=self.project_line(ts,vs)
            if peak is None:continue
            if bold:self.bold.add(j)
            if self.peak is None or peak[1]>self.peak[1]:self.peak=peak
            for part in parts:self.segments.append((part,name,ci,j))
        return self.segments

    def near(self,x,y):
        """Keep the original clipping and distance test, even mid-zoom."""
        if self.segments is not None:
            yield from self.segments
            return
        lo,rise=self.projection[4:6]
        bounds=self.zoom_bounds or self.strip[0]
        for (name,ci,j,_,ts,vs,_),(x0,x1,low,high) in zip(self.lines,bounds):
            if x<x0 or x>x1 or y+6<58+(low-lo)*rise or y-6>58+(high-lo)*rise:continue
            _,parts=self.project_line(ts,vs)
            for part in parts:yield part,name,ci,j

    def zoom_strip(self,cache,X,make_batch):
        """Keep vertices in local frame/value coordinates while the view changes.
        The numeric samples already reflect FPS, modifiers, handles and density.
        Both screen axes can therefore move without uploading every point again.
        """
        key=tuple((ts,vs,bold) for _,_,_,_,ts,vs,bold in self.lines)
        saved=cache.get(self.row)
        if not saved or saved[0]!=key:
            if sum(len(ts) for ts,_,_ in key)>8192:return
            t,v=key[0][0][0],key[0][1][0]
            groups=[]
            bounds=[]
            for ts,vs,bold in key:
                bounds.append((ts[0],ts[-1],min(vs),max(vs)))
                if not groups or groups[-1][0]!=bold:groups.append((bold,[]))
                groups[-1][1].append([(x-t,y-v) for x,y in zip(ts,vs)])
            runs=[(bold,make_batch(paths)) for bold,paths in groups]
            saved=cache[self.row]=key,bounds,(t,v,min(b[2] for b in bounds),max(b[3] for b in bounds),runs)
        # A hover between two zoom events still uses the exact clipped path.
        self.zoom_bounds=[(X(a),X(b),low,high) for a,b,low,high in saved[1]]
        return saved[2]

    def value_strip(self,columns,make_batch):
        """Value-space buffers grouped by emphasis. Never join separate intervals."""
        if self.strip is not None:return self.strip
        self.strip=False
        if not self.lines:return False
        origin=None
        groups=[]
        bounds=[]
        left,length,L,R=self.projection[:4]
        for _,_,_,_,ts,vs,bold in self.lines:
            if len(ts)>128:return False
            coords=columns(tuple(ts),tuple(vs),left,length,L,R)
            if not coords:return False
            pairs,low,high,_=coords
            if origin is None:origin=pairs[0][1]
            bounds.append((pairs[0][0],pairs[-1][0],low,high))
            if not groups or groups[-1][0]!=bold:groups.append((bold,[]))
            groups[-1][1].append([(u,v-origin) for u,v in pairs])
        runs=[(bold,make_batch(paths)) for bold,paths in groups]
        self.strip=(bounds,origin,min(b[2] for b in bounds),max(b[3] for b in bounds),runs)
        return self.strip

    def restyle(self,axis,marks,focus):
        # A selection changes emphasis only. Keep the samples, projection,
        # pick targets and handle geometry of an unchanged channel.
        lines=[(n,i,j,ink,ts,vs,j==focus or bool(marks and
                     (axis,ts[0]) in marks and (axis,ts[-1]) in marks))
                    for n,i,j,ink,ts,vs,_ in self.lines]
        if self.lines==lines:return
        self.lines=lines
        self.bold={line[2] for line in self.lines if line[-1]}
        self.strip=self.strokes=None

    def project_dots(self,X,Y,left,right,bottom,top):
        """Unselected background keys still participate in picking and box select."""
        if self.dots is not None:return
        self.dots=[]
        self.hits=[]
        self.centers=[]
        for (ident,_),(v,meta) in self.points.items():
            x,y=X(ident[-1]),Y(v)
            if not (left+5<x<right-5 and bottom+5<=y<=top-5):continue
            self.dots.append((x,y,self.grouped_ids.get(ident,{ident}),meta))
            self.hits.append((x-7,y-7,14,14,meta))
            self.centers.append((x,y))

    def strokes_for(self,hovered,make_batch):
        """One buffer per consecutive run of equal styles, in original paint order."""
        if self.strokes is None or self.hovered!=hovered:
            groups=[]
            for part,_,_,j in self.segments:
                style=(j in self.bold,j==hovered)
                if not groups or style!=groups[-1][0]:groups.append((style,[]))
                groups[-1][1].append(part)
            self.strokes=[(*style,make_batch(paths)) for style,paths in groups]
            self.hovered=hovered
        return self.strokes


class HandlePreview:
    """One gesture, one fixed channel layout. No objects, F-curves or keys retained.

    A key or handle edit can affect other axes of a vector, its opposite end,
    a scale peer or another selected layer. Refresh each touched property and
    any alias of its curves. Keep modifier-driven and uncached tracks live.
    """
    def __init__(self,scope,tracks,cache,properties,shown,units,moving=()):
        self.scope=scope
        self.cache=cache
        self.shown=shown
        self.units=units
        self.crowded=cache.scope[-1]
        paths={(n,i):(n,fc.data_path) for n,i,fc in tracks}
        edited={fc.as_pointer() for n,i,fc in tracks if paths[n,i] in properties}
        edited.update(moving)
        live=properties|{paths[n,i] for n,i,fc in tracks if fc.as_pointer() in edited}
        if moving:
            # Retiming a component can insert a boundary or slide an interval
            # out of view. Recompute slot offsets in the original group order.
            live.update(paths[t.row] for t in cache.traces if t.group_segments)
        cached={id(trace) for _,trace in cache.current.values()}
        live.update(paths[t.row] for t in cache.traces if id(t) not in cached)
        self.channels=[(n,i,fc.as_pointer(),fc.data_path,fc.array_index,len(fc.keyframe_points))
                       for n,i,fc in tracks if paths[n,i] in live]
        self.fixed={k:v for k,v in cache.current.items() if k[:2] not in live}
        self.order=list(cache.traces)
        self.indices=[i for i,t in enumerate(self.order) if paths[t.row] in live]
        # A merged speed grip has a negative slot number counted across
        # *all* groups, including groups we won't need to sample again.
        self.offsets={}
        offset=0
        for trace in self.order:
            self.offsets[trace.row]=offset
            offset+=len(trace.group_segments)

    def resolve(self,scope,cache,objects,scan):
        if cache is not self.cache or scope!=self.scope or not self.channels:return
        tracks=[]
        for name,index,ptr,path,axis,count in self.channels:
            obj=objects.get(name)
            if not obj:return
            local=scan(obj)
            if index>=len(local):return
            fc=local[index]
            if (fc.as_pointer(),fc.data_path,fc.array_index,len(fc.keyframe_points))!=(ptr,path,axis,count):return
            tracks.append((name,index,fc))
        return tracks

    def merge(self,cache):
        traces=self.order.copy()
        for index,trace in zip(self.indices,cache.traces,strict=True):
            traces[index]=trace
        cache.traces=traces
        cache.current.update(self.fixed)


class TraceCache:
    """Keep only the visible tracks of the previous paint, independently invalidated."""
    scope=None
    def begin(self,scope,marked,hot,active,key,navigating=False):
        # A horizontal translation changes visibility and hit positions but
        # leaves interval sampling density and the curve's numeric data intact.
        self.shifted=(navigating and self.scope is not None and scope[1]!=self.scope[1]
                      and scope[0]==self.scope[0] and scope[2:]==self.scope[2:])
        self.previous=self.current if scope==self.scope or self.shifted else {}
        self.current={}
        self.scope=scope
        self.active=active
        self.key=None if marked else key
        self.marks={}
        for mark in marked:self.marks.setdefault(mark[:2],set()).add(mark[2:])
        self.hot=hot if hot and hot[0]=='key' else None
        self.traces=[]

    def track(self,name,path,ci,channels,ink,gain,offset=None):
        token=name,path,ci
        states=tuple((i,curve_state(fc)) for _,i,fc in channels)
        signature=(states,ink,gain,offset,self.marks.get((name,path)),
                   self.key if self.active==(name,ci) else None,
                   self.hot if self.hot and self.hot[1]==name else None)
        prior=self.previous.get(token)
        unchanged=prior and prior[0][:4]==signature[:4]
        if unchanged and not self.shifted:
            same=prior[0][4:]==signature[4:]
            # Merged speeds also depend on group membership and handle sides.
            if same or offset is None:
                trace=prior[1]
                if not same:
                    marks,focus,hot=signature[4:]
                    trace.background=not marks and not hot
                    if prior[0][4:6]!=signature[4:6]:
                        trace.restyle(channels[0][2].array_index,marks,focus)
                self.current[token]=signature,trace
                self.traces.append(trace)
                return None
        trace=Trace()
        trace.row=name,ci
        trace.background=not self.marks.get((name,path)) and not (self.hot and self.hot[1]==name)
        self.previous_intervals=None
        if all(state is not None for _,state in states):
            if self.shifted and offset is None:
                # Keep only the previous visible intervals, never Blender keys.
                # Merged speed tracks must re-sweep their shared boundaries.
                if unchanged:self.previous_intervals=prior[1].intervals
                trace.intervals={}
            self.current[token]=signature,trace
        self.traces.append(trace)
        return trace

    def points(self,marked,batch):
        selected=[]
        for trace in self.traces:
            if batch and trace.background:
                yield None,trace
                continue
            for (ident,_),point in trace.points.items():
                if ident in marked:selected.append((ident,point))
                else:yield ident,point
        yield from selected

    def collect(self,preview=None):
        if preview:preview.merge(self)
        self.previous.clear()
        data=Trace()
        for trace in self.traces:data.append(trace)
        return data


def selected_range(traces,channels,merged,selection,left,right):
    """Use only the selected interval, including the two neighbours of a lone point.

    Lines already contain the visible speed peaks (including vector magnitudes)
    and unit conversions. Never evaluate a second set of F-curves on mouse move.
    """
    available=set(channels.values())
    times=set()
    start,end=math.inf,-math.inf
    for name,path,axis,t in selection:
        token=(name,path,-1 if (name,path) in merged else axis)
        if token in available:
            times.add(token)
            start,end=min(start,t),max(end,t)
    if not times:return
    if end<left or start>right:return
    # A single selected key in a dense graph only needs its own trace.
    relevant=[trace for trace in traces if channels[trace.row] in times]
    included=set()
    low,high=math.inf,-math.inf
    for name,ci,j,_,ts,vs,_ in (line for trace in relevant for line in trace.lines):
        if start==end:
            if not ts[0]<=start<=ts[-1]:continue
            a,b=left,right
        else:
            a,b=max(start,left),min(end,right)
            if ts[-1]<=a or ts[0]>=b:continue
        included.add((name,ci,j))
        if ts[0]>=a and ts[-1]<=b:
            low=min(low,min(vs))
            high=max(high,max(vs))
        else:
            for i,(t,v) in enumerate(zip(ts,vs)):
                if a<=t<=b:
                    low,high=min(low,v),max(high,v)
                if not i:continue
                for edge in (a,b):
                    if ts[i-1]<edge<t:
                        at=v+(vs[i-1]-v)*(t-edge)/(t-ts[i-1])
                        low,high=min(low,at),max(high,at)
    if low>high:return
    for trace in relevant:
        for _,_,_,v,(_,j,name,ci),_,_,_ in trace.handles:
            if (name,ci,j) in included:
                low,high=min(low,v),max(high,v)
    return low,high


def band(speed,fill,top,bottom):
    available=top-bottom
    # Keep enough room to pick a tangent even in a very short window.
    margin=min(10.,available*.1)
    extent=min(available-2*margin,available*fill/100.)
    y=bottom+(available-extent)/2
    if speed:y=min(y,max(58.,bottom+margin))
    return y,extent


def frame_range(low,high,speed,fill,top,bottom):
    """Convert a fraction of the unobstructed canvas to the graph's ruler coordinates."""
    if speed:low=0.
    height=high-low
    if height<1.e-8:
        height=1.
        if not speed:low-=.5
    y,extent=band(speed,fill,top,bottom)
    unit=height/max(1.,extent)
    lo=low-(y-58)*unit
    return lo,lo+max(1.,top-84)*unit


def comfortable(view,goal,scope):
    """A small resize should leave the handles where the user just released them."""
    mode,_,_,_,top,bottom,fill=scope
    start,extent=band(mode==2,fill,top,bottom)
    lo,hi=view
    ratio=(goal[1]-goal[0])/(hi-lo)
    y=58+(goal[0]-lo)*max(1.,top-84)/(hi-lo)+(start-58)*ratio
    # Test the actual margins, not 'low' and 'high', which live on the inset ruler.
    return (.8<=ratio<=1.1 and y>=bottom+9 and y+ratio*extent<=top-9
            and abs(y-start+(ratio-1)*extent*.5)<extent*.13)


class Framing:
    """Small edits have a dead band. Larger edits settle once, after the gesture."""
    current=target=origin=scope=selection=None
    layer_page=None
    pointer=None
    began=0.
    duration=1/12
    aiming=False
    implicit=None

    def hold(self,bounds):
        self.current=self.target=bounds
        self.origin=self.layer_page=self.pointer=None
        self.aiming=False

    def fit(self,scope,selection,goal,now=None):
        now=time.monotonic() if now is None else now
        new_scope=scope!=self.scope
        new_selection=selection!=self.selection
        self.scope,self.selection=scope,selection
        if self.aiming and not new_selection and not new_scope:
            self.origin=self.layer_page=None
            self.target=self.current
            return self.current
        self.aiming=False
        if new_scope or self.current is None:
            # A different unit (millimetres, degrees, %) has no meaningful transition.
            self.hold(goal)
        elif self.target!=goal:
            if new_selection or not comfortable(self.target,goal,scope):
                # The release paint is already a frame. Start moving on that
                # paint, then follow elapsed time, even under a slow viewport.
                self.origin,self.target,self.began=self.current,goal,now-1/120
        if self.origin:
            t=min(1.,max(0.,(now-self.began)/self.duration))
            if t>=1:self.hold(self.target)
            else:
                w=t*(1.+t*(1.-t))
                # Interpolate the span geometrically so a tall neighbour cannot
                # consume nearly the entire animation on the way to a tiny peak.
                a,b=self.origin
                c,d=self.target
                span=(b-a)*((d-c)/(b-a))**w
                p=(span-(b-a))/((d-c)-(b-a)) if abs((d-c)-(b-a))>1.e-6*(b-a) else w
                lo=a+(c-a)*p
                self.current=lo,lo+span
        return self.current


def latch(value,points,last,reach,extra=2.):
    """Slight hysteresis prevents jitter between two nearby snap targets."""
    if last is not None and abs(value-last)<=reach+extra:return last
    nearest=min(points,key=lambda p:abs(p-value))
    return nearest if abs(value-nearest)<=reach else None


def snap_axis(previous,dx,dy):
    if previous and abs(abs(dx)-abs(dy))<4:return previous
    return 'X' if abs(dx)>=abs(dy) else 'Y'
