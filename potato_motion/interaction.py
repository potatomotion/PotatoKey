# Shared availability checks for PotatoKey menus and command dispatch.

SEGMENTS={'back','forward','linear','hold','ease','late_peak','fast','slow','bounce','elastic','reverse','batch'}

def prepare(view,ctx,rows,cache=None):
    # Reuse read-only snapshots across related entries only while building this popup.
    if cache is None:cache={}
    for i,(text,kind,icon,args) in enumerate(rows):
        if hasattr(args,'children'):
            prepare(view,ctx,args.children,cache)
        elif hasattr(args,'cmd') and kind in ('pm.command','disabled'):
            reason=unavailable(view,ctx,args.cmd,cache)
            if reason:
                args.reason=reason
                rows[i]=(text,'disabled',icon,args)


def unavailable(view,ctx,op,cache=None):
    from . import CHANNEL_ERRORS
    try:
        return check(view,ctx,op,cache)
    except CHANNEL_ERRORS as error:
        return str(error) or '请重新选择'


def check(view,ctx,op,cache):
    from . import (motion,workflow,anchors,comps,origins,animated,check_channel,
                   key_clipboard,clip)
    scene=ctx.scene
    def jobs(read_only=False):
        if cache is None:return None
        if read_only not in cache:
            cache[read_only]=list(motion.key_groups(scene,view.marked,view.axes,read_only))
        return cache[read_only]
    if op in ('layers_cut','layers_copy','layers_paste'):
        workflow.clipboard_targets(view,ctx,op)
    elif op=='anchor_view' and not anchors.state:
        for obj in anchors.targets(view,ctx):
            origins.validate(motion.anchor_ref(obj))
    elif op in ('controller','controller:each','split_layer','comp:pack','duplicate','time_reverse'):
        if ctx.mode!='OBJECT' or ctx.screen.is_animation_playing or view.drag:
            return '请停止播放并回到物体模式'
        if op=='time_reverse':
            if cache is not None:motion.reversal_plan(scene,view.marked,view.axes,jobs())
            return
        if view.solo or (op!='duplicate' and any(space.local_view for _,space in view.solo_areas())):
            return '请先退出独显或局部视图'
        if op=='comp:pack':
            names=view.layers or [o.name for o in ctx.selected_objects] or ([view.obj] if view.obj else [])
            if not names:return '请先选择图层'
            comps.preflight(ctx,{ctx.view_layer.objects[n] for n in names})
        elif op!='controller' or view.layers or view.obj:
            objects=motion.selected(view,ctx)
            if op=='split_layer':motion.split_spans(ctx,objects)
            elif op=='controller':motion.control_targets(objects)
            elif op=='controller:each':
                for o in objects:motion.control_targets([o])
            elif not any(o.name in view.filtered_layers for o in objects):return '请先选择图层'
    elif op.startswith('folder:'):
        from . import folders
        return folders.unavailable(view,ctx,op[7:])
    elif op=='stagger' and len(view.layers)<2 and len(ctx.selected_objects)<2:
        return '至少选 2 个图层'
    elif op=='parent' and not view.obj:return '请先选择图层'
    elif op=='solo_clear' and not view.solo:return '当前没有独显图层'
    elif op=='merge_axes' and not view.axes:return '当前没有分离的维度'
    elif op=='velocity' or op.startswith('align:'):
        if not view.marked:return '请先选择关键帧'
        if op=='velocity' and len({(n,p,t) for n,p,a,t in view.marked})>1:
            return '请选择同一属性的一个关键帧'
        if cache is not None and op.startswith('align:'):
            plan,_=workflow.alignment_plan(view,ctx,op[6:],jobs())
            if not plan:return '关键帧已在目标位置'
    elif op=='keys_copy' and not view.marked:
        if view.picked:
            if not view.keys_in_rows(scene,view.picked):return '请先选择关键帧'
        elif not any(fc.keyframe_points for n in view.layers for fc in animated(scene.objects[n])):
            return '请先选择关键帧、有动画的属性或图层'
    elif op in ('keys_paste','keys_offset','keys_replace') and not key_clipboard:
        return '请先复制关键帧'
    elif op in ('copy_curve','copy_value','paste_curve','paste_value'):
        action,kind=op.split('_')
        if action=='copy':
            if cache is not None:motion.capture_data(scene,view.marked,view.axes,kind,jobs(True))
        elif kind not in motion.parts:return '请先复制缓动曲线' if kind=='curve' else '请先复制数值'
        elif not view.marked:return '请选择已有的目标关键帧'
        elif cache is not None:
            for fc,channel,ids,_ in motion.part_jobs(scene,view.marked,view.axes,kind,jobs=jobs()):
                row=motion.choose_part(motion.parts[kind],channel[2],kind)
                motion.apply_part(fc,ids,row,kind,validate=True)
    elif op in SEGMENTS:
        if op=='ease' and view.marked:return
        if op=='batch' and not clip:return '请先复制缓动曲线'
        obj=scene.objects.get(view.obj)
        channels=animated(obj) if obj else []
        if not 0<=view.idx<len(channels) or view.mode and not (view.marked or view.picked):
            return '请选择有动画的通道'
        fc=channels[view.idx]
        if op=='batch':
            from . import batch_targets,guard
            guard(obj)
            batch_targets(ctx,fc,view.key,view.grouped_property(scene))
            return
        check_channel(fc)
        index=view.key+{'back':-1,'forward':1}.get(op,0)
        if not 0<=index<len(fc.keyframe_points)-1:
            return '没有相邻曲线段' if op in ('back','forward') else '请先选中一段曲线'


DESCRIPTIONS={
    'mode0':'时间轴 · 查看图层与关键帧（1）',
    'mode1':'数值曲线 · 编辑属性值随时间的变化（2）',
    'mode2':'速度曲线 · 调整关键帧之间的速度（3）',
    'fitkeys':'有选中的关键帧就只适配它们，没选就适配整条曲线（F）',
    'smart_fit':'自动调整曲线高度，保持时间范围。选中一个点看前后两段，选中多个点看选区',
    'graph_options':'曲线显示高度、独显、手柄联调与连续性',
    'graph_solo':'只显示当前曲线，再点一次恢复',
    'batch_grips':'拖动所选关键帧的同侧手柄，按各段时长同步调整',
    'join_keys':'平滑所选中间关键帧，拖动一侧时另一侧跟随',
    'free_keys':'分开所选中间关键帧的两侧手柄',
    'toggle_join':'平滑所选中间关键帧，再点一次分开手柄',
    'fit':'显示全部时间（Home）',
    'comp:back':'返回上级合成',
    'comp:menu':'合成 · 创建、切换或设置合成',
    'layers_menu':'图层 · 编辑图层、显示和时间范围',
    'keys_menu':'关键帧 · 复制、对齐和调整缓动',
    'effects':'添加效果，Shift 空格打开快捷搜索',
    'window:curves':'曲线库 · 存放和套用常用曲线（C）',
    'window:align':'对齐 · 摄像机画面或世界 XYZ 轴（D）',
    'window:stagger':'错帧 · 让图层依次先后开始',
    'window:nulls':'空对象 · 新建并绑定所选图层',
    'layout':'行距和列宽 · 调整行高与数值间距',
    'shortcuts':'查看快捷键（Shift /）',
}

TIPS={
    'fx_text':('文字动画','单击展开或使用，右键复制、重命名或删除'),
    'fx_open':('效果','单击展开或收起参数，右键调整顺序或删除'),
    'fx_toggle':('效果开关','单击启用或停用这个效果'),
    'folder':('分组','单击选中整组，双击改名，上下拖改顺序，右键打开菜单'),
    'folder_focus':('分组','单击恢复显示全部图层'),
    'folder_strip':('分组','左右拖动整组，拖两端改长度'),
    'folder_left':('分组入点','拖动修剪整组的开头'),
    'folder_right':('分组出点','拖动修剪整组的结尾'),
    'folder_fold':('分组','单击展开或收起分组'),
    'folder_eye':('可见性','单击显示或隐藏整组'),
    'folder_solo':('独显','单击切换整组，Alt 单击仅此组'),
    'folder_lock':('锁定','单击锁定或解锁整组'),
    'folder_shy':('害羞分组','单击标记或取消整组，表头控制隐藏'),
    'eye':('可见性','单击显示或隐藏图层，拖过多行批量切换'),
    'solo':('独显','单击切换，Alt 单击仅此层，拖动可多选'),
    'lock':('锁定','单击锁定或解锁，拖过多行批量切换'),
    'shy':('害羞图层','单击标记，拖过多行批量设置，表头控制隐藏'),
    'solo_clear':('清除独显','单击恢复其他图层的显示'),
    'blur_all':('运动模糊','单击切换渲染总开关，右键设置快门和采样'),
    'blur':('图层运动模糊','单击或拖动切换，需开启渲染总开关'),
    'blur_unavailable':('图层运动模糊','逐层运动模糊仅适用于 Cycles'),
    'shy_all':('隐藏害羞图层','单击隐藏或显示已标记的图层'),
    'fold_all':('展开或收起全部','单击展开或收起图层属性，有分组时切换全部分组'),
    'expand':('图层属性','单击展开或收起图层'),
    'label':('颜色标签','单击选择图层颜色'),
    'insert':('关键帧秒表','单击增删当前帧，拖动批量打帧，Alt 单击编辑或切换表达式'),
    'key_button':('当前帧关键帧','单击添加或删除，拖过多行批量添加'),
    'channel_key':('通道关键帧','单击增删当前帧，Alt 单击编辑或切换表达式'),
    'default_key':('属性关键帧','单击为当前属性打帧'),
    'earlier':('上一个关键帧','单击跳到此属性的上一个关键帧'),
    'later':('下一个关键帧','单击跳到此属性的下一个关键帧'),
    'expr':('表达式链接','单击编辑，拖到其他属性建立绑定，右键打开菜单'),
    'expr_fold':('表达式编辑器','单击展开或收起表达式'),
    'link':('父级链接','单击选择父级，或拖到目标图层'),
    'matte_link':('遮罩链接','单击选择遮罩，或拖到目标图层'),
    'matte_mode':('遮罩模式','单击打开遮罩选项'),
    'scale_link':('等比缩放','单击切换各维度的联动'),
    'split':('分离维度','单击将各维度分开显示'),
    'join':('合并维度','单击将各维度合并显示'),
    'group':('属性曲线','单击选择属性和关键帧，右键打开属性菜单'),
    'channel':('动画通道','单击选择通道和关键帧，右键打开菜单'),
    'row_height':('行距和列宽','单击或右键打开设置，拖动调整行距'),
    'transform':('变换属性','单击展开或收起变换'),
    'extra':('增量变换','单击展开或收起增量变换'),
    'section':('属性组','单击展开或收起这一组'),
    'clear':('清空搜索','单击取消当前筛选词'),
    'tint':('颜色','单击打开颜色选择器'),
    'dash':('虚线','单击添加或移除虚线'),
    'code_drag':('表达式链接','拖到图层或属性以引用它'),
    'clock':('当前时间','单击切换时间码和帧数，右键打开设置'),
}


def tip_for(item):
    if not item:return
    op=item[0]
    if op=='channel_seek':op='earlier' if item[-1]<0 else 'later'
    return TIPS.get(op)
