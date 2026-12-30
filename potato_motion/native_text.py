"""Blender's own text field, laid over a place in the timeline.

Blender hands the input method only to its own fields. Text that may be Chinese is
typed in one of these, never in a field the timeline draws itself."""
import bpy
from . import language

LEAST=8         # A popup does not get narrower than this many units of 20.
_done=None
_live=False
_hint=''
_quiet=False

class PM_PT_type(bpy.types.Panel):
    bl_idname='PM_PT_type'
    bl_label=''
    bl_space_type='DOPESHEET_EDITOR'
    bl_region_type='WINDOW'
    bl_options={'INSTANCED'}
    bl_ui_units_x=10
    def draw(self,ctx):
        # Only the field: a click on anything else closes the popup.
        self.layout.activate_init=True
        self.layout.prop(ctx.window_manager,'pm_typing' if _live else 'pm_typed',text='',placeholder=_hint)

def _changed(wm,ctx):
    if _quiet or not _done:return
    _done(wm.pm_typing if _live else wm.pm_typed)
    from . import runner
    if runner:runner.area.tag_redraw()

def ask(view,text,x,y,w,done,live=False,hint=''):
    """Edit text over the place that starts at x, is centred on y and about w wide.

    done(text) runs when the field is confirmed, with live also after every key."""
    global _done,_live,_hint,_quiet
    _quiet=True
    try:
        wm=bpy.context.window_manager
        wm.pm_typing=wm.pm_typed=text
    finally:_quiet=False
    _done,_live,_hint=done,live,language.native(hint) if hint else ''
    units=max(LEAST,round(w/20))
    if PM_PT_type.bl_ui_units_x!=units:
        bpy.utils.unregister_class(PM_PT_type)
        PM_PT_type.bl_ui_units_x=units
        bpy.utils.register_class(PM_PT_type)
    view.open_at(x+units*10,y,lambda:bpy.ops.wm.call_panel('INVOKE_DEFAULT',name='PM_PT_type',keep_open=False))

def register():
    bpy.utils.register_class(PM_PT_type)
    text=lambda **k:bpy.props.StringProperty(update=_changed,maxlen=256,**k)
    bpy.types.WindowManager.pm_typed=text(options={'SKIP_SAVE'})
    bpy.types.WindowManager.pm_typing=text(options={'SKIP_SAVE','TEXTEDIT_UPDATE'})

def unregister():
    global _done
    _done=None
    del bpy.types.WindowManager.pm_typed,bpy.types.WindowManager.pm_typing
    bpy.utils.unregister_class(PM_PT_type)
