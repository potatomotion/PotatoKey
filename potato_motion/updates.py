"""Only replace a signed release after confirmation, between modal operations."""
import importlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import addon_utils
import bpy
from . import distribution as feed

ROOT = Path(__file__).resolve().parent
job = available = pending = None
status = ''
last_check = 0.


def addon():
    return sys.modules[__package__]


def tr(zh,en):
    return en if addon().language.current(bpy.context)=='EN' else zh


def redraw():
    for w in bpy.context.window_manager.windows:
        for area in w.screen.areas:
            if area.type in {'PREFERENCES','DOPESHEET_EDITOR'}:
                area.tag_redraw()


def draw(layout):
    if sys.platform!='win32':
        return
    col=layout.column()
    col.enabled=not job and not pending
    if available:
        col.operator('pm.release',text=tr('立即更新至 ','Update to ')+available['version'],icon='IMPORT').apply=True
    else:
        col.operator('pm.release',text=tr('检查更新','Check for updates'),icon='FILE_REFRESH')
    if status:
        layout.label(text=status,translate=False)


def blocked():
    pm=addon()
    r=pm.runner
    if any(w.screen.is_animation_playing for w in bpy.context.window_manager.windows):
        return True
    if pm.spatial.drag or pm.anchors.state or pm.console.busy() or bpy.app.is_job_running('RENDER'):
        return True
    return bool(r and (r.drag or r.solo or r.popup or r.renaming or r.number_edit or
                       r.editors or r.solo_resume))


class PM_OT_release(bpy.types.Operator):
    bl_idname='pm.release'
    bl_label='PotatoKey'
    bl_options={'INTERNAL'}
    apply:bpy.props.BoolProperty(default=False,options={'SKIP_SAVE'})
    allow:bpy.props.BoolProperty(default=False,options={'SKIP_SAVE'})

    @classmethod
    def description(cls,ctx,props):
        if props.apply and available:
            return tr('更新 PotatoKey 到 ','Update PotatoKey to ')+available['version']+tr('，不用重启 Blender',' without restarting Blender')
        return tr('检查 PotatoKey 有没有新版本','Check for a new PotatoKey version')

    def invoke(self,ctx,event):
        # Blender keeps add-ons offline until the user agrees once.
        if not bpy.app.online_access and not bpy.app.online_access_override:
            self.allow=True
            return ctx.window_manager.invoke_props_dialog(self,width=330,title='PotatoKey',confirm_text=tr('允许并继续','Allow'))
        if self.apply and available:
            return ctx.window_manager.invoke_props_dialog(self,width=365,
                title='PotatoKey  '+available['version'],confirm_text=tr('更新','Update'))
        return self.execute(ctx)

    def draw(self,ctx):
        import textwrap
        if self.allow:
            self.layout.label(text=tr('检查更新需要允许 Blender 联网。','Checking for updates needs online access.'),translate=False)
            self.layout.label(text=tr('之后可在 偏好设置 › 系统 › 网络 里关闭。','Change it later in Preferences › System › Network.'),translate=False)
            return
        if not available:return
        notes=available.get('notes',{}).get(tr('zh','en'),'')
        for line in textwrap.wrap(notes[:360],tr(24,45)):
            self.layout.label(text=line,translate=False)
        self.layout.label(text=tr('更新后会自动重新加载插件，无需重启 Blender。',
                                  'The add-on will reload without restarting Blender.'))

    def execute(self,ctx):
        if job or pending:return {'CANCELLED'}
        if self.allow and not bpy.app.online_access:
            ctx.preferences.system.use_online_access=True
        if not bpy.app.online_access:
            self.report({'WARNING'},tr('这次启动的 Blender 不允许联网','Blender was started in offline mode'))
            return {'CANCELLED'}
        if self.apply and (not available or blocked()):
            self.report({'WARNING'},pause_message())
            return {'CANCELLED'}
        start(self.apply,False)
        self.report({'INFO'},status)
        return {'FINISHED'}


def pause_message():
    return tr('请先结束播放、独显或编辑，再更新','Finish playback, solo or editing before updating')


def start(apply,quiet):
    global job,status,last_check
    if job or pending or not bpy.app.online_access:return
    tmp=tempfile.TemporaryDirectory(prefix='potatokey-')
    folder=Path(tmp.name)
    if apply:(folder/'latest.json').write_bytes(available['raw'])
    try:
        python=Path(sys.prefix)/'bin'/'python.exe'
        proc=subprocess.Popen([str(python),'-I','-B',str(ROOT/'distribution.py'),str(folder),
                               'apply' if apply else 'check'],creationflags=subprocess.CREATE_NO_WINDOW,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        job=(proc,tmp,time.monotonic(),apply,quiet)
        last_check=time.monotonic()
        status=tr('正在下载并校验…','Downloading and verifying…') if apply else tr('正在检查更新…','Checking for updates…')
        bpy.app.timers.register(poll,first_interval=.25,persistent=True)
    except OSError:
        tmp.cleanup()
        status=tr('无法启动更新检查','Could not start the update helper')


def poll():
    global job,status,available
    proc,tmp,when,apply,quiet=job
    if proc.poll() is None:
        if time.monotonic()-when<60:return .25
        proc.kill()
        return .25
    job=None
    folder=Path(tmp.name)
    try:
        if proc.returncode:raise ValueError('check failed')
        raw=(folder/'latest.json').read_bytes()
        meta=feed.manifest(raw)
        if feed.version(meta)<=addon().bl_info['version']:
            available=None
            status=tr('已是最新版本','Up to date')
        elif not apply:
            available=dict(meta,raw=raw)
            status=tr('发现新版本 ','Update available ')+meta['version']
        elif blocked():
            status=pause_message()
        else:
            prepare(meta,(folder/'release.zip').read_bytes())
    except Exception:
        if not quiet:traceback.print_exc()
        status='' if quiet else tr('更新失败，请检查网络和更新包后重试','Update failed. Check connection and package.')
    finally:
        tmp.cleanup()
    redraw()
    if not quiet and not pending and status:
        def message(menu,ctx):
            draw(menu.layout)
        bpy.context.window_manager.popup_menu(message,title='PotatoKey')


def prepare(meta,data):
    global pending,status
    if blocked() or pending or ROOT.name!='potato_motion' or __package__!='potato_motion':
        raise RuntimeError('Not ready')
    old=addon()
    if feed.version(meta)<=old.bl_info['version']:raise ValueError('Old version')
    backups=ROOT.parent.parent/'.potatokey-backups'
    backups.mkdir(exist_ok=True)
    work=Path(tempfile.mkdtemp(dir=backups,prefix=time.strftime('%Y%m%d-%H%M%S-')))
    stage=work/'new'
    stage.mkdir()
    try:
        info=feed.unpack(meta,data,stage)
        if info['blender']>bpy.app.version:raise ValueError('Blender version')
        if (ROOT/'__init__.py').read_bytes().splitlines()[0]!=old._loaded_info:
            raise RuntimeError('Another installation changed on disk')
    except Exception:
        shutil.rmtree(work,ignore_errors=True)
        raise
    r=old.runner
    view=None
    if r:
        view=(r.win,r.area,r.scene_id,{k:getattr(r,k) for k in
            ('layers','marked','picked','obj','prop','axis','idx','key','graph_scope','native_selection',
             'key_anchor','range_anchor','value_axes','hide_shy','full_lights','graph_tips')},
             (r.auto_previous,r.auto_manual,r.win.scene.tool_settings.use_keyframe_insert_auto))
        r.stop()
    # Let Blender retire the modal operator before its type is unregistered.
    wm=bpy.context.window_manager
    timer=wm.event_timer_add(.05,window=view[0] if view else wm.windows[0])
    pending=(old,view,work,timer,time.monotonic(),feed.version(meta))
    status=tr('正在重新加载…','Reloading…')
    bpy.app.timers.register(commit,first_interval=.15,persistent=True)


def prune(backups,keep=3):
    # Only folders named by this updater or the installer.
    names=sorted((p for p in backups.iterdir() if p.is_dir() and re.match(r'\d{8}-\d{6}-',p.name)),key=lambda p:p.name)
    for p in names[:-keep]:shutil.rmtree(p,ignore_errors=True)


def restore(pm,old,view,success):
    pm._view_cache.update(old._view_cache)
    pm.updates.status=tr('更新完成','Updated') if success else tr('更新失败，已恢复旧版','Update failed. Previous version restored.')
    pm.updates.last_check=time.monotonic()
    if view:
        w,area,uid,props,auto=view
        if (w in list(bpy.context.window_manager.windows) and w.scene.session_uid==uid
                and area in list(w.screen.areas) and area.type=='DOPESHEET_EDITOR' and area.ui_type=='TIMELINE'):
            region=next(r for r in area.regions if r.type=='WINDOW')
            with bpy.context.temp_override(window=w,area=area,region=region):
                bpy.ops.pm.view('INVOKE_DEFAULT')
                r=pm.runner
                if r:
                    for k,v in props.items():setattr(r,k,v)
                    r.auto_previous,r.auto_manual,enabled=auto
                    w.scene.tool_settings.use_keyframe_insert_auto=enabled
                    r.say(pm.updates.status)
    redraw()


def commit():
    global pending
    old,view,work,timer,began,version=pending
    wm=bpy.context.window_manager
    active=any(op.bl_idname.startswith('PM_OT_') for w in wm.windows for op in w.modal_operators)
    if active and time.monotonic()-began<3:return .1
    wm.event_timer_remove(timer)
    pending=None
    if active or blocked() or old.runner or (view and not old._view_cache):
        shutil.rmtree(work,ignore_errors=True)
        restore(old,old,view if old._view_cache and not old.runner else None,False)
        return
    backup=work/'previous'
    def load():
        for name in list(sys.modules):
            if name==__package__ or name.startswith(__package__+'.'):sys.modules.pop(name)
        importlib.invalidate_caches()
        mod=addon_utils.enable(__package__,default_set=False,persistent=True)
        if not mod or Path(mod.__file__).resolve().parent!=ROOT:raise RuntimeError('Activation failed')
        return mod
    try:
        addon_utils.disable(__package__,default_set=False)
        ROOT.rename(backup)
        (work/'new').rename(ROOT)
        pm=load()
        if pm.bl_info['version']!=version:raise ValueError('Loaded wrong version')
    except Exception:
        traceback.print_exc()
        if getattr(sys.modules.get(__package__),'__addon_enabled__',False):
            addon_utils.disable(__package__,default_set=False)
        if backup.exists():
            if ROOT.exists():ROOT.rename(work/'failed')
            backup.rename(ROOT)
        restore(load(),old,view,False)
        return
    restore(pm,old,view,True)
    try:prune(work.parent)
    except OSError:pass


def periodic():
    if not bpy.app.background and bpy.app.online_access and not job and not pending:
        prefs=bpy.context.preferences.addons.get(__package__)
        if prefs and prefs.preferences.auto_check and (not last_check or time.monotonic()-last_check>=21600):
            start(False,True)
    return 21600.


def register():
    bpy.utils.register_class(PM_OT_release)
    if sys.platform=='win32' and not bpy.app.background:
        bpy.app.timers.register(periodic,first_interval=12,persistent=True)


def unregister():
    global job,pending
    for fn in (periodic,poll,commit):
        if bpy.app.timers.is_registered(fn):bpy.app.timers.unregister(fn)
    if job:
        proc,tmp,*_=job
        if proc.poll() is None:proc.kill();proc.wait()
        tmp.cleanup()
        job=None
    if pending:
        bpy.context.window_manager.event_timer_remove(pending[3])
        shutil.rmtree(pending[2],ignore_errors=True)
        pending=None
    bpy.utils.unregister_class(PM_OT_release)
