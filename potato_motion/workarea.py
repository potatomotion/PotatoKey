"""One range for the work area, playback and rendering.

Blender plays the preview range but renders the scene range. While a work area
is set, both hold the same frames and the composition's own length is kept here,
so the layers stay as long as they were."""

COMP='_pm_comp_range'  # composition start, end, then the range both sides last agreed on
LAST=1048574


def stored(s):
    row=s.get(COMP)
    try:row=[int(v) for v in row] if row is not None else None
    except (TypeError,ValueError):return None
    return row if row and len(row)==4 and row[0]<=row[1] else None

def comp(s):
    """First and last frame of the composition, whatever the work area is."""
    row=stored(s)
    return (row[0],row[1]) if row else (s.frame_start,s.frame_end)

def write(s,prefix,a,b):
    # Each setter pushes the other end when they would cross.
    setattr(s,prefix+'end',max(getattr(s,prefix+'start'),b))
    setattr(s,prefix+'start',a)
    setattr(s,prefix+'end',b)

def set_comp(s,a,b):
    if COMP in s:del s[COMP]
    s.use_preview_range=False
    write(s,'frame_',a,b)

def set_work(s,a,b,keep=False):
    a=max(0,min(LAST,round(a)))
    b=max(a,min(LAST,round(b)))
    first,last=comp(s)
    if (a,b)==(first,last) and not keep:
        s.use_preview_range=True
        write(s,'frame_preview_',a,b)
        set_comp(s,first,last)
        return
    s[COMP]=[first,last,a,b]
    s.use_preview_range=True
    write(s,'frame_preview_',a,b)
    write(s,'frame_',a,b)

def sync(s):
    """Follow edits made in Blender's own fields: the stopwatch, the preview range or the output range."""
    if s.library or not s.is_editable:return False
    row=stored(s)
    if not s.use_preview_range:
        if not row:return False
        set_comp(s,row[0],row[1])
        return True
    preview=s.frame_preview_start,s.frame_preview_end
    output=s.frame_start,s.frame_end
    if row and preview==output==(row[2],row[3]):return False
    set_work(s,*(output if row and preview==(row[2],row[3]) else preview),keep=True)
    return True
