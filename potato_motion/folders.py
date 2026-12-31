"""Layer folders: the Outliner's collections and parent groups in the timeline.

Blender's own tree is the single source for nesting and order. Both editors read
the same sort indices, so a change on either side shows up in the other."""
import json
import re
from array import array
from bisect import bisect_left,bisect_right
from types import SimpleNamespace
import bpy
from . import compositions as comps, workarea

ROOT=0
LAST=1<<30
MUTED=(.55,.55,.55,1.)
NAME='\0folder:'  # Followed by the collection's number. No layer can be called that.
stale=True


class Item:
    """A layer, with the layers parented to it inside the same collection."""
    def __init__(self,ob,col,link,folder):
        # RNA is used within one redraw or one event only.
        self.ob=ob
        self.name=ob.name
        self.uid=ob.session_uid
        self.col=col        # The collection that really holds it.
        self.link=link
        self.folder=folder  # The folder it is displayed in.
        self.above=None     # The parent layer it is nested under.
        self.kids=[]
        self.num=None
        self.open=False

    def walk(self):
        yield self
        for kid in self.kids:yield from kid.walk()

    def members(self):
        """Shown layers in display order, itself included."""
        return [n.ob for n in self.walk() if n.num is not None]

    def names(self):
        return [n.name for n in self.walk() if n.num is not None]


class Folder(Item):
    def __init__(self,col,layer,parent,link):
        self.ob=None
        self.col=col
        self.layer=layer
        self.link=link
        self.name=col.name
        self.uid=col.session_uid if parent else ROOT
        self.folder=parent
        self.home=parent.col if parent else None
        self.above=None
        self.kids=[]
        self.num=None
        self.open=False
        self.proxy=SimpleNamespace(name=NAME+str(self.uid),session_uid=-1)

    def everything(self):
        return [n.ob for n in self.walk() if n.ob]


def natural(name):
    parts=re.split(r'(\d+)',name.casefold())
    return tuple(int(p) if i%2 else p for i,p in enumerate(parts))


def outliners():
    ctx=bpy.context
    windows=getattr(ctx.window_manager,'windows',())
    for win in sorted(windows,key=lambda w:w!=ctx.window):
        for area in win.screen.areas:
            if area.type=='OUTLINER' and area.spaces.active.display_mode=='VIEW_LAYER':yield area


def sorting():
    return next((area.spaces.active.sort_method for area in outliners()),'CUSTOM')


def rank(mode,pos,item,nested=False):
    layer=item.ob is not None
    if mode=='NONE':return layer,pos
    if mode=='ALPHA':return layer,natural(item.name) if layer else pos
    index=item.link.parented_sort_index if nested else item.link.sort_index
    # The Outliner numbers new entries last, in name order, on its next redraw.
    if index<0:return LAST,layer,natural(item.name) if layer else pos
    return index,layer,pos


def tree(scene,layer=None,mode=None):
    """Everything in the scene as the Outliner nests and sorts it."""
    mode=mode or sorting()
    seen=set()
    def build(col,layer,parent,link):
        node=Folder(col,layer,parent,link)
        layers={c.collection.session_uid:c for c in layer.children} if layer else {}
        entries=[]
        for pos,(child,link) in enumerate(zip(col.children,col.collection_children)):
            sub=layers.get(child.session_uid)
            if layer and not sub:continue
            folder=build(child,sub,node,link)
            entries.append((rank(mode,pos,folder),folder))
        own={}
        # A disabled collection keeps its row, but the view layer does not have its objects.
        listed=() if layer and layer.exclude else zip(col.objects,col.collection_objects)
        for pos,(ob,link) in enumerate(listed):
            uid=ob.session_uid
            if uid in seen:continue
            seen.add(uid)
            own[uid]=pos,Item(ob,col,link,node)
        nested={}
        for uid,(pos,item) in own.items():
            up=item.ob.parent
            home=own.get(up.session_uid) if up else None
            if home:
                item.above=home[1]
                nested.setdefault(up.session_uid,[]).append((rank(mode,pos,item,True),item))
            else:entries.append((rank(mode,pos,item),item))
        key=lambda entry:entry[0]
        for uid,kids in nested.items():own[uid][1].kids=[n for _,n in sorted(kids,key=key)]
        node.kids=[n for _,n in sorted(entries,key=key)]
        return node
    return build(scene.collection,layer,None,None)


def movable(view,ctx,folder):
    """Names of the unlocked layers a folder shows."""
    return [n for n in folder.names() if not ctx.view_layer.objects[n].pm_lock]


def live(view,ctx,folder):
    """Still selected as a whole."""
    names=movable(view,ctx,folder)
    return folder.uid in view.folder_picks and (set(names)<=set(view.layers) if names else view.pick_layers==view.layers)


def chosen(view,ctx,root=None):
    """The folders selected as folders, outermost only."""
    if not view.folder_picks:return []
    found=[]
    def visit(node):
        for kid in node.kids:
            if kid.ob:continue
            if live(view,ctx,kid):found.append(kid)
            else:visit(kid)
    if root is None:
        root=current(view,ctx)
        # The folder being looked at on its own is a folder like any other.
        if root.uid and live(view,ctx,root):return [root]
    visit(root)
    return found


def pick(view,uids):
    """Mark folders as selected. Call after the layer selection has been applied."""
    view.folder_picks=set(uids)
    view.pick_layers=list(view.layers)


def pick_lit(view,ctx):
    """Folders lit because all their layers are selected count as selected themselves, however that came about."""
    rows=set(view.layers)
    if not rows:return
    held={uid for uid in view.folder_picks if (f:=find(ctx,uid)) and live(view,ctx,f)}
    pick(view,held|{n.uid for n in current(view,ctx).walk() if not n.ob and n.uid and not view.folder_open.get(n.uid)
                    and (names:=movable(view,ctx,n)) and rows.issuperset(names)})


def items(view,ctx,root):
    """Entries that move in the list: folders selected as a whole, then single layers."""
    folders=chosen(view,ctx,root)
    inside={n.uid for f in folders for n in f.walk()}
    names=set(view.targets(ctx,view.layers[-1],True)) if view.layers else set()
    loose={n.uid for n in tops([n for n in root.walk() if n.ob and n.name in names and n.uid not in inside])}
    loose.update(f.uid for f in folders)
    return [n for n in root.walk() if n.uid in loose]


def units(view,ctx):
    """The selected layers, with a folder counting as one."""
    groups=[movable(view,ctx,f) for f in chosen(view,ctx)]
    groups=[g for g in groups if g]
    inside={n for g in groups for n in g}
    return groups+[[n] for n in view.layers if n not in inside and (ob:=ctx.view_layer.objects.get(n)) and not ob.pm_lock]


def trims(spans,side,offset):
    """Frames each strip changes by when the edge around all of them moves. None: nothing would be left."""
    if side=='right':
        edge=max(b for _,b in spans)
        if offset>0:return [offset if b==edge else 0 for _,b in spans]
        return [None if a>edge+offset else min(0,edge+offset-b) for a,b in spans]
    edge=min(a for a,_ in spans)
    if offset<0:return [offset if a==edge else 0 for a,_ in spans]
    return [None if b<edge+offset else max(0,edge+offset-a) for a,b in spans]


def limits(spans,side):
    if side=='right':return max(a for a,_ in spans)-max(b for _,b in spans),1048573-max(b for _,b in spans)
    return -1048573-min(a for a,_ in spans),min(b for _,b in spans)-min(a for a,_ in spans)


def grab(view,ctx,side,e,uid,x,y):
    """Take hold of a folder's strip, or of one of its ends."""
    from . import span
    folder=next((n for n in current(view,ctx).walk() if n.uid==uid),None)
    if not folder:return
    held=not (e.shift or e.ctrl)
    if held:
        pick_lit(view,ctx)
        lit=movable(view,ctx,folder)
        held=live(view,ctx,folder) or bool(lit) and set(lit)<=set(view.layers)
    if not held:select(view,ctx,folder,e.shift,e.ctrl)
    names=movable(view,ctx,folder)
    if not names or not set(names)<=set(view.layers):return
    scene=ctx.scene
    # The layer at the folder's own edge stands for it when snapping.
    lead=(max if side=='right' else min)(names,key=lambda n:span(scene.objects[n],scene)[int(side=='right')])
    view.move_names=view.strip_group(scene,lead)
    view.strip_units=units(view,ctx) if side!='move' else ()
    view.strip_click_only=held and len(view.move_names)>1
    view.drag=(side,lead,'folder',uid),x,y
    view.offset=0
    view.snap_target=None


def shifted(view,scene,side,offset):
    """Offset of every layer while a strip is dragged."""
    from . import span
    result={}
    for names in view.strip_units:
        moved=trims([span(scene.objects[n],scene) for n in names],side,offset)
        result.update((n,d or 0) for n,d in zip(names,moved))
    return result


def active(view,ctx):
    """The selected folder holding the active layer."""
    return next((f for f in chosen(view,ctx) if view.obj in f.names()),None)


def bounds(view,ctx,folder):
    from . import span
    spans=[span(ctx.scene.objects[n],ctx.scene) for n in movable(view,ctx,folder) or folder.names()]
    return min(a for a,_ in spans),max(b for _,b in spans)


def timing(view,ctx,folder,start,jump,trim):
    """The layer keys for in and out points, for a whole folder."""
    from . import span
    scene=ctx.scene
    edge=bounds(view,ctx,folder)[0 if start else 1]
    if jump:
        scene.frame_set(edge)
        if not view.left<=edge<=view.left+view.length:view.left=edge-.5*view.length
        return
    names=movable(view,ctx,folder)
    if not names:raise ValueError('请先解锁图层')
    now=scene.frame_current
    if not trim:
        if now!=edge:view.edit('move',delta=now-edge,value=json.dumps(view.strip_group(scene,names[-1])))
        return
    side='left' if start else 'right'
    plan={}
    kept=0
    for group in units(view,ctx):
        spans=[span(scene.objects[n],scene) for n in group]
        at=min(a for a,_ in spans) if start else max(b for _,b in spans)
        for n,d in zip(group,trims(spans,side,now-at)):
            if d is None:kept+=1
            elif d:plan[n]=d
    if plan:view.edit(side,value=json.dumps({'names':list(plan),'offsets':list(plan.values())}))
    if kept:view.say(f'{kept} 个图层整段在播放头另一边，没有修剪')


def order(objects,scene,root=None):
    pool={ob.session_uid:ob for ob in objects}
    out=[pool.pop(n.uid) for n in (root or tree(scene)).walk() if n.ob and n.uid in pool]
    return out+list(pool.values())


def write(node):
    """Store the current order of one level where the Outliner keeps it."""
    folder=isinstance(node,Folder)
    kids=node.kids
    if folder:
        if not kids or not (node.col.is_editable or node.col.is_embedded_data):return
        for i,kid in enumerate(kids):
            if kid.link.sort_index!=i:kid.link.sort_index=i
        return
    if not kids or not kids[0].col.is_editable:return
    # Children in other collections share this numbering, so reuse the same slots.
    slots=sorted(k.link.parented_sort_index for k in kids)
    if slots[0]<0 or len(set(slots))<len(slots):slots=range(len(kids))
    for i,kid in zip(slots,kids):
        if kid.link.parented_sort_index!=i:kid.link.parented_sort_index=i


def custom(scene):
    """Adopt the order on screen before the first manual change."""
    mode=sorting()
    if mode=='CUSTOM':return
    for node in tree(scene,mode=mode).walk():write(node)
    remember(scene)
    for area in outliners():area.spaces.active.sort_method='CUSTOM'


def permute(scene,uids):
    """Put these entries in this order; every other entry keeps its place."""
    custom(scene)
    place={uid:i for i,uid in enumerate(uids)}
    for node in tree(scene).walk():
        slots=[i for i,k in enumerate(node.kids) if k.uid in place]
        if len(slots)<2:continue
        for i,kid in zip(slots,sorted((node.kids[i] for i in slots),key=lambda k:place[k.uid])):node.kids[i]=kid
        write(node)
    remember(scene)
    for area in outliners():area.tag_redraw()


def front(scene,names):
    """New layers come first in their own level, above its folders, as in After Effects."""
    custom(scene)
    place={scene.objects[n].session_uid:i for i,n in enumerate(names)}
    for node in tree(scene).walk():
        new=[k for k in node.kids if k.uid in place]
        if not new:continue
        node.kids=sorted(new,key=lambda k:place[k.uid])+[k for k in node.kids if k.uid not in place]
        write(node)
    remember(scene)
    for area in outliners():area.tag_redraw()


def store(scene,names):
    permute(scene,[scene.objects[n].session_uid for n in names])


def adopt(scene):
    """Move the layer order saved by older versions into the Outliner, once."""
    ranks=scene.get('_pm_layer_order')
    if ranks is None:return
    from . import motion
    objects=list(motion.split_order(scene.objects))
    if len(ranks) and scene.is_editable:
        objects.sort(key=lambda ob:ranks.get(motion.stack_id(ob),-1))
        store(scene,[ob.name for ob in objects])
    del scene['_pm_layer_order']


def display(ctx):
    """Every collection the Outliner lists is a folder here, the default one included."""
    return tree(ctx.scene,ctx.view_layer.layer_collection)


def main(ctx,root):
    """The folder a composition shows elsewhere. What leaves it would vanish there, so it stays the top level."""
    col=comps.root(ctx.scene)
    return next((k for k in root.kids if not k.ob and k.col==col),None) if col else None


def home(ctx,root):
    """The one folder everything lies in: a composition's own, or the default collection of a new file."""
    folders=[k for k in root.kids if not k.ob]
    if len(folders)==1 and (folders[0].col.get(comps.TAG) or re.fullmatch(r'(Collection|集合)( ?\d+|\.\d+)?',folders[0].name)):return folders[0]
    return main(ctx,root)


def current(view,ctx):
    """The displayed tree, limited to layers that pass the list's filter."""
    root=display(ctx)
    root=next((n for n in root.walk() if view.isolated and n.uid==view.isolated),root)
    for node in root.walk():
        if node.ob:node.num=view.layer_numbers.get(node.name)
    return root


def display_order(ctx):
    """Build the Outliner tree only once per paint when it covers the whole scene.

    An object linked to several collections can have its first link in an
    excluded branch. In that case keep the scene's original layer numbers.
    """
    root=display(ctx)
    def complete(node):
        return (not node.layer.exclude and len(node.layer.children)==len(node.col.children)
                and all(complete(k) for k in node.kids if not k.ob))
    return root,order(ctx.view_layer.objects,ctx.scene,root if complete(root) else None)


def listing(view,ctx,entries,root=None):
    """Rows as (number, object, folder, hidden); a folder's own row has no object."""
    root=root or display(ctx)
    nums={ob.name:num for num,ob in entries}
    whole=len(entries)==len(ctx.view_layer.objects)
    for node in root.walk():
        if node.ob:node.num=nums.get(node.name)
    forced=bool(view.search)
    rows=[]
    childless=set()
    # Operator fields go through RNA. Keep the inner traversal on Python locals.
    containers=view.containers={}
    trails=view.trails={}
    view.treeing=False
    nests=view.nests={}
    concealed=view.veiled=set()
    folder_open=view.folder_open={}
    view.unfolded=False
    base=home(ctx,root)
    view.home=base.uid if base else ROOT
    # As in the Outliner it starts open, so a new file shows its layers.
    if base:view.folds.setdefault(base.uid,True)
    # Blender needs this collection for instancing. In its own timeline it is
    # the root, never a selectable or collapsible group around every layer.
    content=main(ctx,root)
    top={ROOT,content.uid} if content else {ROOT}
    if content:
        if view.isolated==content.uid:view.isolated=ROOT
        view.folder_picks.discard(content.uid)
        content.open=folder_open[content.uid]=True
    inner=view.inner=set()  # Folders and layers that can be taken out of a folder.
    if view.folder_picks:view.folder_picks={n.uid for n in root.walk() if not n.ob and live(view,ctx,n)}
    isolated,folds,old_leaves=view.isolated,view.folds,view.childless
    selected,picks=set(view.layers),view.folder_picks
    def emit(parent,folder,trail,hidden,veiled,picked=False):
        for node in parent.kids:
            if node is content:
                emit(node,folder,trail,hidden,veiled or node.layer.hide_viewport or node.col.hide_viewport,picked)
                continue
            if not node.ob:
                names=node.names()
                if not names and not whole:continue
                trails[node.uid]=trail
                if node.folder.uid not in top:inner.add(node.uid)
                view.treeing=True
                node.open=folder_open[node.uid]=forced or node.uid==isolated or folds.get(node.uid,False)
                # A folder selected as a whole already shows it on its own row.
                taken=picked or node.uid in picks
                if not node.open and (len(names)>1 or taken) and selected.issuperset(names):view.peek.difference_update(names)
                view.unfolded|=node.open and not hidden and node.uid not in (view.isolated,view.home)
                rows.append((0,None,node,hidden))
                emit(node,node,trail+(tint(ctx,node.col) or MUTED,),hidden or not node.open,veiled or node.layer.hide_viewport or node.col.hide_viewport,taken)
                continue
            # One child is a chain, not a branch: list it flat. The parent column says the rest.
            chain=len(node.kids)<2
            if chain:childless.add(node.uid)
            elif node.uid in old_leaves:
                # Just became a branch: do not make its children vanish.
                folds.setdefault(node.uid,True)
            if node.num is None and (not node.kids or not node.names()):continue
            trails[node.name]=trail
            if node.num is None:
                emit(node,folder,trail,hidden,veiled)
                continue
            containers[node.name]=ROOT if node.folder.uid in top else node.folder.uid
            if veiled:concealed.add(node.name)
            rows.append((node.num,node.ob,folder,hidden))
            if chain:emit(node,folder,trail,hidden,veiled)
            elif (size:=len(node.names()))>1:
                node.open=folder_open[node.uid]=forced or folds.get(node.uid,False)
                nests[node.name]=node.uid,node.open,size-1
                view.treeing=True
                view.unfolded|=node.open and not hidden
                emit(node,folder,trail+(None,),hidden or not node.open,veiled)
    only=next((n for n in root.walk() if n.uid==isolated),None) if isolated else None
    if only:emit(SimpleNamespace(kids=[only]),root,(),False,False)
    else:
        view.isolated=ROOT
        emit(root,root,(),False,False)
        view.childless=childless
    return rows


def folder_header(folder):
    # Do not retain a Folder: it links back to the entire RNA tree.
    col=SimpleNamespace(color_tag=folder.col.color_tag,hide_render=folder.col.hide_render,
                        hide_viewport=folder.col.hide_viewport)
    layer=SimpleNamespace(exclude=folder.layer.exclude,hide_viewport=folder.layer.hide_viewport)
    return SimpleNamespace(uid=folder.uid,name=folder.name,open=folder.open,
                           proxy=folder.proxy,col=col,layer=layer,stats=folder_stats(folder))


class ScrollIndex:
    """Map a row range to the layers it intersects, including a partial first layer."""
    def __init__(self,rows,keyed=None,shown=None):
        self.length=len(rows)
        self.starts=[]
        self.items=[]
        for pos,(ob,kind,data) in enumerate(rows):
            if kind==-1:
                item=ob.name,ob.session_uid,None
            elif kind==-11:
                header=folder_header(data)
                if keyed is not None:
                    header.quiet=tuple(ob.name for ob in unseen(data,keyed,shown))
                item=None,None,header
            else:continue
            self.starts.append(pos)
            self.items.append(item)

    def move(self,page,start,count,view,scene,objects,summaries):
        if not self.starts or not 0<=start<self.length:return False
        first=bisect_right(self.starts,start)-1
        if first<0:return False
        end=bisect_left(self.starts,start+count,lo=first)
        page.skip=start-self.starts[first]
        page.items=self.items[first:end]
        if not view.mode:
            # Resolve the member list only when a new folder enters the timeline.
            # Off-screen folders must not cause F-curve scans during an idle paint.
            for _,_,folder in page.items:
                if folder is None or folder.uid in summaries:continue
                names,ids=folder.stats[:2]
                if not names:continue
                members={n:objects.get(n) for n in names}
                if any(not o or o.session_uid not in ids for o in members.values()):return False
                quiet=[members[n] for n in folder.quiet]
                summaries[folder.uid]=member_summary(view,scene,folder.uid,members.values(),quiet)
        return True


class GraphPage:
    """Keep just the visible layer names and folder decorations for a gesture.
    Re-resolve the objects and rebuild their property rows from current RNA on
    every paint. Release, cancel or a changed layout goes through listing().
    """
    def __init__(self,scope,rows,start,count,depth):
        self.scope=scope
        self.depth=depth
        self.items=[]
        first=start
        while first>0 and rows[first][1] not in (-1,-11):first-=1
        self.skip=start-first
        for obj,i,folder in rows[first:start+count]:
            if i==-1:self.items.append((obj.name,obj.session_uid,None))
            elif i==-11:
                self.items.append((None,None,folder_header(folder)))

    def resolve(self,objects,numbers):
        rows=[]
        for name,uid,folder in self.items:
            if folder:
                rows.append((0,None,folder,False))
                continue
            obj=objects.get(name)
            if not obj or obj.session_uid!=uid or name not in numbers:return None
            rows.append((numbers[name],obj,None,False))
        return rows


def folder_stats(folder):
    members=folder.members()
    return ([o.name for o in members],{o.session_uid for o in members},
            bool(members) and all(o.pm_lock for o in members),
            bool(members) and all(o.pm_shy for o in members))


def find(ctx,uid):
    return next((n for n in display(ctx).walk() if n.uid==uid),None)


def tint(ctx,col):
    tag=col.color_tag
    if not tag.startswith('COLOR_'):return None
    return (*ctx.preferences.themes[0].collection_color[int(tag[-2:])-1].color[:3],1.)


def unseen(node,layers,folders):
    """Layers under a folder whose keys show neither on their own rows nor on a subfolder's."""
    for kid in node.kids:
        if not kid.ob and kid.uid in folders:continue
        if kid.num is not None and kid.name not in layers:yield kid.ob
        yield from unseen(kid,layers,folders)


def summary(view,scene,folder,layers=(),folders=()):
    """In, out and unseen key times of a whole folder, refreshed only after an edit."""
    return member_summary(view,scene,folder.uid,folder.members(),list(unseen(folder,layers,folders)))


def member_summary(view,scene,uid,members,quiet):
    global stale
    from . import animated,span
    if stale and not view.drag and not bpy.context.screen.is_animation_playing:
        view.folder_cache={}
        stale=False
    key=(uid,*workarea.comp(scene),hash(tuple(ob.session_uid for ob in members)),
         hash(tuple(ob.session_uid for ob in quiet)))
    if key not in view.folder_cache:
        spans=[]
        times=set()
        for ob in members:
            spans.append(span(ob,scene))
        for ob in quiet:
            for fc in animated(ob):times.update(k.co.x for k in fc.keyframe_points)
        view.folder_cache[key]=(min(a for a,_ in spans),max(b for _,b in spans),sorted(times))
    return view.folder_cache[key]


def writable(col):
    if not col.is_editable and not col.is_embedded_data or col.library or col.override_library:
        raise ValueError('不能修改链接的分组')


def cid(col):
    return ROOT if col.is_embedded_data else col.session_uid


def tops(items):
    """Drop entries whose parent layer moves as well."""
    chosen={n.uid for n in items}
    def carried(node):
        node=node.above
        while node:
            if node.uid in chosen:return True
            node=node.above
    return [n for n in items if not carried(n)]


def carry(items,col):
    """Names to relink for a move; layers nested under an item travel with it."""
    moves=[]
    for item in items:
        if item.ob:moves+=[n.name for n in item.walk() if n.col!=col]
        elif item.home!=col:moves.append(item.uid)
    return moves


def check(items):
    for item in items:
        if not item.ob:
            writable(item.col)
            writable(item.home)
            continue
        for node in item.walk():
            writable(node.col)
            if node.ob.pm_lock:raise ValueError('请先解锁图层')


def place(ctx,jobs):
    """Each job is (names to relink, collection id, entry order). Nothing else changes."""
    scene=ctx.scene
    custom(scene)
    nodes=list(tree(scene).walk())
    layers={n.name:n for n in nodes if n.ob}
    holders={cid(n.col):n.col for n in nodes if not n.ob}
    boxes={n.uid:n for n in nodes if not n.ob and n.folder}
    moves=[]
    nests=[]
    for names,target,_ in jobs:
        if not names:continue
        if target not in holders or any(n not in (layers if isinstance(n,str) else boxes) for n in names):raise ValueError('图层已变更')
        writable(holders[target])
        for name in names:
            if not isinstance(name,str):
                node=boxes[name]
                writable(node.home)
                if any(cid(k.col)==target for k in node.walk() if not k.ob):raise ValueError('不能把分组放进自己里面')
                if node.home!=holders[target] and node.col==comps.root(scene):raise ValueError('这是合成的主集合，不能单独处理')
                if node.home!=holders[target]:nests.append((node.col,node.home,holders[target]))
                continue
            node=layers[name]
            writable(node.col)
            if node.ob.pm_lock:raise ValueError('请先解锁图层')
            if node.col!=holders[target]:moves.append((node.ob,node.col,holders[target]))
    for ob,source,target in moves:
        # Memberships in other collections stay as they are.
        if ob.name not in target.objects:target.objects.link(ob)
        source.objects.unlink(ob)
    if nests:renest(ctx,nests)
    if moves or nests:ctx.view_layer.update()
    for *_,uids in jobs:permute(scene,uids)


FLAGS='exclude','hide_viewport','holdout','indirect_only'

def renest(ctx,nests):
    """Move collections. Blender forgets the switches of their view layer entries, so put those back."""
    def entries(layer):
        yield layer
        for kid in layer.children:yield from entries(kid)
    cols={c.session_uid for col,*_ in nests for c in (col,*col.children_recursive)}
    saved=[(vl,entry.collection.session_uid,[getattr(entry,f) for f in FLAGS]) for vl in ctx.scene.view_layers
           for entry in entries(vl.layer_collection) if entry.collection.session_uid in cols]
    for col,old,new in nests:
        if col.name not in new.children:new.children.link(col)
        old.children.unlink(col)
    ctx.view_layer.update()
    for vl,uid,flags in saved:
        entry=next((e for e in entries(vl.layer_collection) if e.collection.session_uid==uid),None)
        if entry:
            for name,value in zip(FLAGS,flags):
                if getattr(entry,name)!=value:setattr(entry,name,value)


def spliced(level,items,at):
    """Entry ids of a level with the items inserted before position at."""
    moving={n.uid for n in items}
    kids=[k.uid for k in level.kids]
    head=[u for u in kids[:at] if u not in moving]
    return head+[n.uid for n in items]+[u for u in kids[at:] if u not in moving]


def nudge(view,ctx,where):
    """Jobs for up, down, top and bottom, each inside the layer's own level."""
    from . import motion
    root=current(view,ctx)
    jobs=[]
    held={n.uid for n in items(view,ctx,root)}
    for level in root.walk():
        kids=[k.uid for k in level.kids if k.names() or k.uid in held]
        moving=[k.uid for k in level.kids if k.uid in held]
        if moving:
            seq=motion.stack_order(kids,moving,where)
            if seq!=kids:jobs.append(([],ROOT,seq))
    return jobs


def drop(view,ctx,y):
    """(job, line height) for the pointer while dragging layers."""
    view.drop_folder=view.drop_label=None
    root=current(view,ctx)
    nodes=list(root.walk())
    by_name={n.name:n for n in nodes if n.ob}
    by_uid={n.uid:n for n in nodes}
    base=home(ctx,root)
    held=items(view,ctx,root)
    spots={}
    for low,high,name in view.layer_rows:
        if name in by_name:
            node=by_name[name]
            spots[node.uid]=(low,spots.get(node.uid,(low,high))[1])
    for low,high,uid in view.folder_rows:
        if uid in by_uid:spots[uid]=(low,high)
    if not spots or not held:return None,None
    rows=sorted(((high,low,by_uid[uid]) for uid,(low,high) in spots.items()),key=lambda row:-row[0])
    high,low,node=next((row for row in rows if y>=row[1]),rows[-1])
    level=None
    if not node.ob and node is not root and any(node in n.walk() for n in held if not n.ob) or node.ob and any(node in n.walk() for n in held if not n.ob):
        return None,None
    if node is root or y<low and view.isolated:
        # Only this folder is listed, so nothing can be dropped beside it.
        level,at=root,0 if node is root else len(root.kids)
        after=True
    elif y<low:
        # Below the list: behind the last top-level entry.
        # Layers of the one main collection stay in it.
        while node.above or node.folder is not root and (node.folder is not base or any(n is base for n in held)):node=node.above or node.folder
        after=True
    elif node.ob:
        after=y<=(low+high)/2
        if after and node.open and node.kids and all(n.above is node for n in held):level,at=node,0
    else:
        edge=(high-low)*.25
        after=y<low+edge
        if not node.layer.exclude and (low+edge<=y<=high-edge or after and node.open):
            view.drop_folder=node.uid if not after else None
            level,at=node,0 if after else len(node.kids)
            if not after and all(n.folder is node and not n.above for n in held):return None,low
    if level is None:
        # Parenting is animation data: only the parent column changes it.
        while node.above and any(n.above is not node.above for n in held):node,after=node.above,True
        level=node.above or node.folder
        at=level.kids.index(node)+after
        col=node.col if node.ob else node.home
        if after:
            ids={n.uid for n in node.walk()}
            low=min([l for u,(l,_) in spots.items() if u in ids] or [low])
    else:col=level.col if not level.ob else level.kids[0].col
    inmost=main(ctx,root)
    if level is root and inmost and not any(n is inmost for n in held):
        # Beside a composition's main collection a layer would be missing wherever the composition is used.
        level,at=inmost,0 if at<=root.kids.index(inmost) else len(inmost.kids)
        col=level.col
    if not level.ob and any(n.above and n.col==col for n in held):
        view.drop_folder=-1  # No insertion line.
        view.drop_label='有父级的图层请先解除父级'
        return None,low
    folder=level if not level.ob else level.folder
    if any(n.folder is not folder for n in held):
        view.drop_label='移入 '+folder.name if folder.uid else '移出分组'
    seq=spliced(level,held,at)
    moved=carry(held,col)
    if not moved and seq==[k.uid for k in level.kids]:return None,low if after else high
    return (moved,cid(col),seq,folder.uid),low if after or view.drop_folder else high


def create(ctx,names,uids=()):
    root=display(ctx)
    items=[n for n in root.walk() if n.uid in uids and not n.ob]
    inside={n.uid for f in items for n in f.walk()}
    items+=tops([n for n in root.walk() if n.ob and n.name in names and n.uid not in inside])
    order=[n.uid for n in root.walk()]
    items.sort(key=lambda n:order.index(n.uid))
    if not items:raise ValueError('请先选择图层')
    check(items)
    def path(node):
        out=[]
        while node:=node.folder:out.insert(0,node)
        return out
    # The innermost folder around all of them.
    parent=[level[0] for level in zip(*map(path,items)) if all(n is level[0] for n in level)][-1]
    if parent is root:parent=main(ctx,root) or root
    # Take the place of the first layer when it sits directly in that folder.
    first=next((n for n in items if n.folder is parent and not n.above),None)
    holder=(first.col if first.ob else first.home) if first else parent.col
    writable(holder)
    custom(ctx.scene)
    number=1
    while f'分组 {number}' in bpy.data.collections:number+=1
    col=bpy.data.collections.new(f'分组 {number}')
    holder.children.link(col)
    ctx.view_layer.update()
    uids=[]
    for kid in parent.kids:
        if kid is first:uids.append(col.session_uid)
        if kid not in items:uids.append(kid.uid)
    place(ctx,[(carry(items,col),col.session_uid,[n.uid for n in items]),([],ROOT,uids)])
    return col


def take_out(ctx,names,uids=()):
    root=display(ctx)
    top=root,main(ctx,root)
    items=[n for n in root.walk() if n.uid in uids and not n.ob and n is not root and n.folder not in top]
    inside={n.uid for f in root.walk() if f.uid in uids and not f.ob for n in f.walk()}
    items+=tops([n for n in root.walk() if n.ob and n.name in names and n.folder not in top and n.uid not in inside])
    if not items:raise ValueError('所选图层不在分组里')
    check(items)
    jobs=[]
    for folder in {id(n.folder):n.folder for n in items}.values():
        moving=[n for n in items if n.folder is folder]
        jobs.append((carry(moving,folder.home),cid(folder.home),
                     spliced(folder.folder,moving,folder.folder.kids.index(folder)+1)))
    place(ctx,jobs)
    return [n.name for n in items if n.ob]


def check_sole(folder):
    col=folder.col
    writable(col)
    writable(folder.home)
    if any(comps.root(s)==col for s in bpy.data.scenes):raise ValueError('这是合成的主集合，不能单独处理')
    if any(ob.instance_collection==col for ob in bpy.data.objects):
        raise ValueError('这个分组正被实例引用，请先单独处理')
    holders=[c for c in bpy.data.collections if col.name in c.children and c.children[col.name]==col]
    holders+=[s for s in bpy.data.scenes if col.name in s.collection.children and s.collection.children[col.name]==col]
    if len(holders)>1:raise ValueError('这个分组被多处使用，请先单独处理')


def dissolve(ctx,folder):
    check_sole(folder)
    custom(ctx.scene)
    col,home=folder.col,folder.home
    kids=folder.folder.kids
    at=kids.index(folder)
    uids=[k.uid for k in kids[:at]+folder.kids+kids[at+1:]]
    for ob in list(col.objects):
        if ob.name not in home.objects:home.objects.link(ob)
    for child in list(col.children):
        if child.name not in home.children:home.children.link(child)
    bpy.data.collections.remove(col)
    ctx.view_layer.update()
    permute(ctx.scene,uids)


def prune(ctx,uids):
    """Remove folders that were deleted as a whole. One that still holds something stays."""
    gone=0
    for node in reversed(list(display(ctx).walk())):
        if node.ob or not node.folder:continue
        up=node
        while up and up.uid not in uids:up=up.folder
        if not up or node.col.all_objects or node.col.children:continue
        try:check_sole(node)
        except ValueError:continue
        bpy.data.collections.remove(node.col)
        gone+=1
    if gone:ctx.view_layer.update()
    return gone


def blueprint(view,ctx):
    """The selected folders with their layers, as plain data."""
    def describe(node):
        rows=[]
        def visit(parent):
            for kid in parent.kids:
                if kid.ob:
                    rows.append((kid.name,cid(kid.col)))
                    visit(kid)
                else:rows.append(describe(kid))
        visit(node)
        return {'name':node.col.name,'tag':node.col.color_tag,'render':node.col.hide_render,'view':node.col.hide_viewport,
                'home':cid(node.home),'uid':node.uid,'rows':rows,'tags':[(t.name,t.frame,tuple(t.color)) for t in node.col.pm_tags]}
    return [describe(f) for f in chosen(view,ctx)]


def rebuild(ctx,plans,names,dest=None):
    """New folders for copied layers. names: original name -> copy. dest: where a paste put them."""
    if not plans:return []
    scene=ctx.scene
    custom(scene)
    holders={cid(n.col):n.col for n in tree(scene).walk() if not n.ob}
    order=[]
    def make(plan,home):
        col=bpy.data.collections.new(plan['name'])
        col.color_tag=plan['tag']
        col.hide_render,col.hide_viewport=plan['render'],plan['view']
        for name,frame,color in plan.get('tags',()):
            tag=col.pm_tags.add()
            tag.name,tag.frame,tag.color=name,frame,color
        home.children.link(col)
        order.append(col.session_uid)
        for row in plan['rows']:
            if isinstance(row,dict):
                make(row,col)
                continue
            ob=scene.objects.get(names.get(row[0],''))
            if not ob:continue
            col.objects.link(ob)
            source=dest or holders.get(row[1])
            if source and ob.name in source.objects:source.objects.unlink(ob)
            order.append(ob.session_uid)
        return col
    made=[]
    for plan in plans:
        home=dest or holders.get(plan['home']) or scene.collection
        # A copy next to a composition's main collection would not show in the composition.
        if home==scene.collection:home=comps.root(scene) or home
        col=make(plan,home)
        made.append(col.session_uid)
        ctx.view_layer.update()
        level=next((n for n in tree(scene).walk() if n.col==home and not n.ob),None)
        kids=[k.uid for k in level.kids if k.uid!=col.session_uid]
        at=kids.index(plan['uid']) if not dest and plan['uid'] in kids else 0
        kids.insert(at,col.session_uid)
        permute(scene,kids)
    permute(scene,order)
    return made


def finish(view,label):
    global stale
    stale=True
    bpy.ops.ed.undo_push(message='PotatoKey · '+label)
    view.native_selection=view.selection_state(bpy.context)
    view.redraw_views()


def select(view,ctx,folder,add=False,toggle=False):
    names=[n for n in folder.names() if not ctx.view_layer.objects[n].pm_lock]
    chosen=set(names)
    if toggle and chosen and chosen<=set(view.layers):names=[n for n in view.layers if n not in chosen]
    elif toggle:names=[n for n in view.layers if n not in chosen]+names
    elif add and (view.layers or view.obj):
        extend(view,ctx,names)
        view.folder_picks.add(folder.uid)
        return
    held=view.folder_picks if add or toggle else set()
    off=toggle and folder.uid in held and live(view,ctx,folder)
    view.apply_layer_selection(ctx,names)
    pick(view,held-{folder.uid} if off else held|{folder.uid})
    view.anchor_rows=tuple(n for n in folder.names() if n in chosen and n in view.layers)


def extend(view,ctx,names,toggle=False):
    """Shift: every row from the last plain click to this one, whole folders included."""
    at={n:i for i,n in enumerate(view.filtered_layers)}
    held=view.anchor_rows
    keep=set(view.folder_picks)
    single=view.range_anchor if view.range_anchor in view.layers else next((n for n in reversed(view.layers) if n in at),view.obj)
    anchor=[n for n in held or (single,) if n in at]
    names=[n for n in names if n in at]
    if not names:return
    spots=[at[n] for n in (*anchor,*names)]
    rows=[n for n in list(at)[min(spots):max(spots)+1] if n in names or not ctx.view_layer.objects[n].pm_lock]
    # The clicked end becomes the active layer, as with a layer range.
    if anchor and at[names[0]]<at[anchor[0]]:rows.reverse()
    if toggle:rows=[n for n in view.layers if n not in set(rows)]+rows
    # Folders between the two ends count as selected themselves.
    already=set(view.folder_picks) if toggle else set()
    view.apply_layer_selection(ctx,rows)
    pick(view,already|{n.uid for n in current(view,ctx).walk() if not n.ob and n.names() and set(movable(view,ctx,n))<=set(rows)
                    and (not view.folder_open.get(n.uid) or n.uid in keep)})
    view.range_anchor=single if single in rows else rows[-1]
    view.anchor_rows=held


def fold(view,folder,state):
    view.folds[folder.uid]=state
    if not state:
        # Really collapse, including rows kept visible by selection or U.
        names=set(folder.names())-{folder.name if folder.ob else None}
        view.peek-=names
        view.pinned-=names


def fold_all(view,ctx,state):
    for uid in view.folder_open:
        if state or uid!=view.home:view.folds[uid]=state
    if not state:
        view.peek.clear()
        view.pinned.clear()
    view.scroll=0


def press(view,ctx,e,args,x,y):
    """Handle a click on a folder row."""
    op,uid=args
    # The list's own filter applies, so hidden layers are never swept along.
    folder=next((n for n in current(view,ctx).walk() if n.uid==uid),None)
    if not folder:return
    names=folder.names()
    if op=='folder_focus':
        view.isolated=ROOT
        return
    if op=='folder_fold':
        if view.search or uid==view.isolated:return
        fold(view,folder,not view.folder_open.get(uid,False))
        return
    if op=='folder_eye':
        if folder.layer.exclude:
            command(view,ctx,f'exclude:{uid}')
            return
        folder.layer.hide_viewport=not folder.layer.hide_viewport
        finish(view,'分组显示')
        return
    if op=='folder_lock':
        editable=[n for n in names if ctx.view_layer.objects[n].is_editable]
        if editable:view.layer_edit('layers_lock',editable[0],value=json.dumps(editable))
        return
    if op=='folder_shy':
        members=[ctx.view_layer.objects[n] for n in names]
        editable=[ob.name for ob in members if ob.is_editable]
        if editable:
            view.layer_edit('layers_shy',editable[0],value=json.dumps(editable),delta=int(not all(ob.pm_shy for ob in members if ob.is_editable)))
            if view.hide_shy:view.filter_shy(ctx)
        return
    if op=='folder_solo':
        if ctx.mode!='OBJECT':
            view.report({'INFO'},'请在物体模式切换独显')
            return
        ids={ctx.view_layer.objects[n].session_uid for n in names}
        wanted=ids if e.alt else view.solo-ids if ids<=view.solo else view.solo|ids
        if wanted:view.apply_solo(ctx,wanted)
        elif view.solo:view.end_solo()
        return
    if folder.ob:return
    import time
    prior,stamp,px,py=view.last_name_click
    now=time.monotonic()
    token=('folder',uid)
    if not (e.shift or e.ctrl) and (e.value=='DOUBLE_CLICK' or (prior==token and abs(x-px)<5 and abs(y-py)<5
            and now-stamp<ctx.preferences.inputs.mouse_double_click_time*.001)):
        rename(view,folder)
        return
    view.last_name_click=(token,now,x,y)
    if not (e.shift or e.ctrl):pick_lit(view,ctx)
    group=live(view,ctx,folder) and len(units(view,ctx))+len(chosen(view,ctx))>2 and not (e.shift or e.ctrl)
    if not group:select(view,ctx,folder,e.shift,e.ctrl)
    if not (e.shift or e.ctrl):
        view.drop_line=None
        view.drag=('stack','',group,uid),x,y


def rename(view,folder):
    try:writable(folder.col)
    except ValueError as exc:
        view.report({'WARNING'},str(exc))
        return
    uid,name=folder.uid,folder.col.name
    def done(text):
        node=find(bpy.context,uid)
        if not node:return
        node.col.name=text
        finish(view,'分组改名')
    view.ask_name(uid,name,done)


def menu(view,ctx,uid):
    folder=next((n for n in current(view,ctx).walk() if n.uid==uid),None)
    if not folder:return
    if not live(view,ctx,folder):select(view,ctx,folder)
    opened=view.folder_open.get(uid,False)
    group=chosen(view,ctx)
    members=[ctx.view_layer.objects[n] for f in group for n in f.names()]
    names=[n for f in group for n in movable(view,ctx,f)]
    empty=not view.layers
    from . import workflow
    def draw(menu,context):
        root=menu.layout
        def item(row,label,cmd):row.operator('pm.command',text=label).cmd=cmd
        item(root,'收起分组' if opened else '展开分组',f'folder:fold:{uid}')
        if view.isolated==uid:item(root,'显示全部图层','folder:unfocus')
        else:item(root,'只看这个分组',f'folder:focus:{uid}')
        root.separator()
        switches=root.submenu('开关')
        item(switches,'启用分组' if folder.layer.exclude else '停用分组',f'folder:exclude:{uid}')
        if not folder.layer.exclude:item(switches,'显示' if all(f.layer.hide_viewport for f in group) else '隐藏',f'folder:eye:{uid}')
        item(switches,'渲染时显示' if folder.col.hide_render else '渲染时隐藏',f'folder:render:{uid}')
        if members:
            item(switches,'解锁' if all(o.pm_lock for o in members) else '锁定',f'folder:lock:{uid}')
            item(switches,'取消害羞' if all(o.pm_shy for o in members) else '害羞分组',f'folder:shy:{uid}')
            item(switches,'取消独显' if {o.session_uid for o in members}<=view.solo else '独显',f'folder:solo:{uid}')
        item(switches,'显示害羞图层' if view.hide_shy else '隐藏害羞图层','shy_all')
        arrange=root.submenu('排列')
        for title,cmd in (('置顶','top'),('上移一层','up'),('下移一层','down'),('置底','bottom')):item(arrange,title,f'folder:{cmd}:{uid}')
        if members:
            timing=root.submenu('时间')
            item(timing,'转到入点    I','layer:I')
            item(timing,'转到出点    O','layer:O')
            if names:
                timing.separator()
                item(timing,'入点移至播放头    [','layer:start')
                item(timing,'出点移至播放头    ]','layer:end')
                item(timing,'修剪入点    Alt [','layer:trim_start')
                item(timing,'修剪出点    Alt ]','layer:trim_end')
                if any(ctx.scene.objects[n].pm_span for n in names):item(timing,'取消修剪','layer:reset_span')
                timing.separator()
                item(timing,'分割图层    Ctrl Shift D','split_layer')
        from . import tag_at,tag_open
        cols=[f.col for f in group if f.uid and tag_open(f.col)]
        frame=ctx.scene.frame_current
        if cols:
            marks=root.submenu('标签')
            for label,action,rows in (('添加标记…','add',[c for c in cols if not tag_at(c,frame)]),
                                      ('编辑当前帧标记…','edit',[c for c in cols if tag_at(c,frame)]),
                                      ('删除当前帧标记','remove',[c for c in cols if tag_at(c,frame)])):
                if rows:item(marks,label,'tag:'+json.dumps([action,[NAME+str(c.session_uid) for c in rows],frame]))
        tags=root.submenu('分组颜色')
        now=folder.col.color_tag
        for i,label in enumerate(TAGS):
            tag=f'COLOR_{i:02d}' if i else 'NONE'
            tags.operator('pm.command',text=label,icon='CHECKMARK' if tag==now else 'NONE').cmd=f'folder:tag:{uid}:{tag}'
        root.separator()
        if members:
            reveal=root.submenu('显示')
            item(reveal,'关键帧属性    U','show')
            item(reveal,'全部时间    Home','fit')
            item(reveal,'图层工作区    Ctrl Alt B','range')
            item(reveal,'重置工作区范围','reset_work')
        if names:
            item(root,'添加效果…','effects')
            item(root,'对齐…    D','window:align')
            create=root.submenu('创建')
            item(create,'控制空对象','controller')
            if len(names)>1:item(create,'每层各绑一个空对象','controller:each')
            item(create,'居中锚点','pivot:XZ:4')
        if not empty:item(root,'编入新分组    Ctrl G','folder:new')
        if any(f.uid in view.inner for f in group):item(root,'移出分组    Ctrl Shift G','folder:out')
        if len(group)==1:item(root,'转为合成',f'folder:comp:{uid}')
        elif names:item(root,'预合成…','comp:pack')
        root.separator()
        if names:
            item(root,'剪切分组    Ctrl X','layers_cut')
            item(root,'复制分组    Ctrl C','layers_copy')
        if workflow.layer_clip:item(root,'粘贴图层    Ctrl V','layers_paste')
        if names:item(root,'原位复制分组    Ctrl D','duplicate')
        item(root,'反选','layer:invert')
        item(root,'重命名…',f'folder:rename:{uid}')
        item(root,'解散分组',f'folder:dissolve:{uid}')
        item(root,'删除分组',f'folder:delete:{uid}')
        root.separator()
        item(root,'展开全部分组','folder:open_all')
        item(root,'收起全部分组','folder:close_all')
    view.set_divider_cursor(False)
    view.open_menu(draw)


TAGS='无颜色','红色','橙色','黄色','绿色','蓝色','紫色','粉色','棕色'


def unavailable(view,ctx,cmd):
    """Reason text for a greyed menu entry, or None."""
    action,_,uid=cmd.partition(':')
    if action in ('new','out','dissolve','comp','restore') and (ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.drag):
        return '请停止播放并回到物体模式'
    if action=='delete' and (ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.drag):return '请停止播放并回到物体模式'
    if action=='new' and not view.layers:return '请先选择图层'
    if action=='out' and not (any(f.uid in view.inner for f in chosen(view,ctx)) or any(view.containers.get(n) for n in view.layers)):return '所选图层不在分组里'
    if action in ('comp','restore') and (view.solo or any(space.local_view for _,space in view.solo_areas())):
        return '请先退出独显或局部视图'
    if action=='restore':comps.check_restore(ctx.scene.objects.get(view.obj))
    if action in ('dissolve','comp'):
        folder=find(ctx,int(uid))
        if not folder:return '分组已变更'
        if action=='dissolve':check_sole(folder)
        else:comps.check_group(ctx,folder)


def command(view,ctx,cmd):
    action,_,uid=cmd.partition(':')
    try:
        if action=='new':
            names=view.targets(ctx,view.layers[-1])
            col=create(ctx,names,{f.uid for f in chosen(view,ctx)})
            view.peek-=set(names)
            pick(view,{col.session_uid})
            finish(view,'新建分组')
            view.say('已编入 '+col.name)
            return
        if action=='out':
            names=[n for n in view.targets(ctx,view.layers[-1]) if view.containers.get(n)] if view.layers else []
            view.peek|=set(take_out(ctx,names,{f.uid for f in chosen(view,ctx)}))
            view.reveal=True
            finish(view,'移出分组')
            return
        if action=='unfocus':
            view.isolated=ROOT
            view.area.tag_redraw()
            return
        if action in ('comp','restore'):
            reason=unavailable(view,ctx,cmd)
            if reason:raise ValueError(reason)
        if action=='restore':
            col=comps.to_group(ctx,ctx.scene.objects[view.obj])
            view.layers,view.obj=[],''
            finish(view,'还原为分组')
            view.say('已还原为分组 '+col.name)
            return
        if action in ('open_all','close_all'):
            fold_all(view,ctx,action=='open_all')
            return
        uid,_,extra=uid.partition(':')
        folder=next((n for n in current(view,ctx).walk() if n.uid==int(uid)),None)
        if not folder:raise ValueError('分组已变更')
        if action in ('eye','lock','shy','solo'):
            from .workflow import SwitchStroke
            SwitchStroke(view,ctx,action,folder.uid,0).finish(view,ctx,False)
            return
        if action in ('exclude','render'):
            group=chosen(view,ctx)
            if folder.uid not in {f.uid for f in group}:group=[folder]
            if action=='render':
                for f in group:writable(f.col)
                state=not folder.col.hide_render
                for f in group:f.col.hide_render=state
                finish(view,'分组渲染')
                return
            if view.solo or any(space.local_view for _,space in view.solo_areas()):raise ValueError('请先退出独显或局部视图')
            state=not folder.layer.exclude
            uids={f.uid for f in group}
            if state:
                gone={o.name for f in group for o in f.everything()}
                view.apply_layer_selection(ctx,[n for n in view.layers if n not in gone])
            for f in group:f.layer.exclude=state
            ctx.view_layer.update()
            pick(view,uids)
            finish(view,'停用分组' if state else '启用分组')
            return
        if action in ('top','up','down','bottom'):
            view.arrange(ctx,action)
            return
        if action=='tag':
            for f in chosen(view,ctx) or [folder]:
                writable(f.col)
                f.col.color_tag=extra
            finish(view,'分组颜色')
            return
        if action=='delete':
            view.delete_layers(ctx)
            return
        if action=='select':select(view,ctx,folder)
        elif action=='fold':fold(view,folder,not view.folder_open.get(folder.uid,False))
        elif action=='rename':rename(view,folder)
        elif action=='dissolve':
            dissolve(ctx,folder)
            finish(view,'解散分组')
        elif action=='focus':
            view.isolated=folder.uid
            view.scroll=0
            view.area.tag_redraw()
        elif action=='comp':
            layer=comps.from_group(ctx,folder)
            view.isolated=ROOT
            view.search=''
            view.apply_layer_selection(ctx,[layer.name])
            view.reveal=True
            finish(view,'转为合成')
            view.say('已转为合成 '+layer.name)
    except (ValueError,RuntimeError) as exc:
        view.report({'WARNING'},str(exc))
        view.say(str(exc))


# Blender 5.3 numbers the targets inside an object's Drivers entry as if they were
# list entries of their own. The Outliner sorts correctly, then overwrites the place
# of every layer some driver reads (opacity, spatial paths, links) while drawing.
# So keep the numbers from before that, and put them back without another redraw.
SLOTS='sort_index','parented_sort_index'
places={}
healer=None

def numbers(col):
    n=len(col.objects)
    uids=array('i',[0])*n
    col.objects.foreach_get('session_uid',uids)
    rows=[]
    for name in SLOTS:
        rows.append(array('i',[0])*n)
        col.collection_objects.foreach_get(name,rows[-1])
    return uids,rows

def remember(scene):
    places.clear()
    if scene:places.update((c.session_uid,numbers(c)) for c in [scene.collection,*scene.collection.children_recursive])

def driven(ids):
    """Of these objects, the ones any object, its data, material or nodes has a driver on."""
    wanted=set(ids)
    found=set()
    done=set()
    def scan(owner):
        if not owner or owner.session_uid in done:return
        done.add(owner.session_uid)
        ad=owner.animation_data
        for fc in ad.drivers if ad else ():
            for var in fc.driver.variables:
                for target in var.targets:
                    if target.id and target.id.session_uid in wanted:found.add(target.id.session_uid)
        scan(getattr(owner,'node_tree',None))
    for ob in bpy.context.scene.objects:
        scan(ob)
        if ob.data:
            scan(ob.data)
            scan(getattr(ob.data,'shape_keys',None))
        for slot in ob.material_slots:scan(slot.material)
        if len(found)==len(wanted):break
    return found

def heal():
    scene=bpy.context.scene
    hurt=[]
    for col in [scene.collection,*scene.collection.children_recursive]:
        old=places.get(col.session_uid)
        if not old:continue
        uids,rows=numbers(col)
        if rows==old[1] and uids==old[0]:continue
        before={u:k for k,u in enumerate(old[0])}
        for name,row,was in zip(SLOTS,rows,old[1]):
            bad=[(i,u,was[before[u]]) for i,u in enumerate(uids) if u in before and was[before[u]]>=0 and row[i]!=was[before[u]]]
            if bad:hurt.append((col,name,row,bad))
    if hurt:
        ids=driven(u for *_,bad in hurt for _,u,_ in bad)
        for col,name,row,bad in hurt:
            bad=[r for r in bad if r[1] in ids]
            if not bad or not (col.is_editable or col.is_embedded_data):continue
            for i,_,value in bad:row[i]=value
            col.collection_objects.foreach_set(name,row)
    remember(scene)


@bpy.app.handlers.persistent
def changed(scene=None,graph=None,*_):
    global stale
    stale=True
    if graph is None or any(isinstance(u.id,(bpy.types.Scene,bpy.types.Collection)) for u in graph.updates):
        remember(scene if isinstance(scene,bpy.types.Scene) else bpy.context.scene)


def register():
    global healer
    if SLOTS[0] in bpy.types.CollectionObject.bl_rna.properties:
        healer=bpy.types.SpaceOutliner.draw_handler_add(heal,(),'WINDOW','POST_PIXEL')
    for handlers in (bpy.app.handlers.depsgraph_update_post,bpy.app.handlers.undo_post,
                     bpy.app.handlers.redo_post,bpy.app.handlers.load_post):
        handlers.append(changed)


def unregister():
    global healer
    if healer:bpy.types.SpaceOutliner.draw_handler_remove(healer,'WINDOW')
    healer=None
    places.clear()
    for handlers in (bpy.app.handlers.depsgraph_update_post,bpy.app.handlers.undo_post,
                     bpy.app.handlers.redo_post,bpy.app.handlers.load_post):
        if changed in handlers:handlers.remove(changed)
