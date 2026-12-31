"""Local display strings only. Never install a global Blender translation table."""
from functools import lru_cache
import re

import bpy
from bpy.utils import previews

LANGUAGES=(('ZH','中文'),('EN','English'),('SPUD','土豆语'))
icons=None
session='ZH'


def current(ctx):
    addon=ctx.preferences.addons.get(__package__)
    return addon.preferences.language if addon and hasattr(addon.preferences,'language') else session


def button_menu(menu,ctx):
    # Blender calls this hook for every button, also outside the Timeline.
    op=getattr(ctx,'button_operator',None)
    if not op or not ctx.area or ctx.area.ui_type!='TIMELINE':return
    if op.bl_rna.identifier!='PM_OT_view':return
    layout=menu.layout
    layout.separator()
    from . import updates
    updates.draw(layout)
    layout.separator()
    layout.label(text='语言 / Language',translate=False)
    for code,label in LANGUAGES:
        layout.operator('pm.language',text=label,translate=False,
                        icon='CHECKMARK' if current(ctx)==code else 'BLANK1').code=code


class PM_OT_language(bpy.types.Operator):
    bl_idname='pm.language'
    bl_label='语言 / Language'
    bl_description='PotatoKey · 语言 / Language'
    bl_options={'INTERNAL'}
    code:bpy.props.EnumProperty(items=[(code,label,'') for code,label in LANGUAGES],options={'SKIP_SAVE'})

    def execute(self,ctx):
        global session
        session=self.code
        addon=ctx.preferences.addons.get(__package__)
        if addon:addon.preferences.language=session
        for w in ctx.window_manager.windows:
            for a in w.screen.areas:
                if a.ui_type=='TIMELINE':a.tag_redraw()
        return {'FINISHED'}


# potatomotion.cn small mascot, 32/64 px alpha masks in Blender row order.
def mascot_alpha(size):
    import base64,zlib
    masks={
        32:(
            b"eNq9k0soRHEUxk8GE1Iew2g88s4o8pyyIY+VRCmkSDKy8VioIaU0WZEsKJQFq5kkJQazUDSTxyw8bpqw8I6IkUYZM6bPvXfI"
            b"886Os7jnO/f37/xP3z2X6I8jNt/fHa62o+Hbq+5uqmnmVRsjO3xokX7j+7c0CxmnCtDXAwtT3lVMVORJvoVETY1kuqRipHuz"
            b"bSXOMVLqwcbEIozNG9COAqoXTE7DuIVdzQWyiOQwlS3DpnfAsQKs3eBgCli1WLSnQCV7idTJEAX5k1QuIkkYBSv8SBxCYjEF"
            b"2I75eczOSD7LW6NcA6a08CIPM3w5iCYuRdlg9uaE5B4XnCcTqON5NhguJQEWH05EAPYgopjnuzfnVl0W1WsKXHWltoR9LkH1"
            b"ZkgmrCk/jO3Hjte77sSV4isVDeMm7qMcwIvK5xPONeEs9fP5VgdO1DmBvA6v0gHzsq8NkzWsy0/mTcP6ESvMtT+/dGL73An4"
            b"Q+Mlot+XwetRObIX4GZbzvXMghusZts/VwjiTOhi0g6tgUK8A/HsQiJfiCtRStSLdCEefG1XD8HgIThAxjagC3X3OyRE0//G"
            b"K8wcuuI="
        ),
        64:(
            b"eNrtV3tMjWEYfztiRyVlyJFQaC6lLNNGs8htGovJfTKX3DIMLZe535om/kglTf5wGWW0wsxlJpIwLSa5TFop5HZylFP7ed7v"
            b"+8453zlO5/L9xzx/nPf9Pc/ze7/3fZ7nvRzG/svfLT5ztm3rrZy+7BOAhy52vBbEcQ/fIXLd1vI9jIWCy0uVbfpqIIGxsM+I"
            b"N+l6E28nSwZq8tKD7Hw+DTjH2EagVm3UuZcBTV7HgMLOKjufZ5vJi7FBzcBYk7LHB2DUHJrFj6/1WYSDu1ij+vE1bwFyqbkH"
            b"JFJjCFYlENW+VAgAruy7iSoN1yZlC9kIzVnKm4TvoJZmeZ3ASb5iNq7isrCKuS1AAOucVg+DlMUOHHECqAilWNUBu/010/XA"
            b"XeZRRcbDPp4PCERNIf+ixZPm5rQCpXwcr9AzMJfW0vstvG1u5L/6kgpB+7Xewg36cHEha6lfnHoKNqTJiu7tRCkQsQQWMTY1"
            b"v7ZJW564uJIb36xKraZvXlt+l6P0wIwGQJezuqju/c2Y6DNlP4GGHoYYh5FHppBTP67rELl0RVRHxtwGBnUjODphWQg1XSMi"
            b"/ajxcOeOrjR2mTFHXl+AEqeqvr9ezKgkxUBjNzMHD1dLirtaBhbSjJNM8BDBGHnR5Na9SjJje2bXvksxjZlHhJEm60SCJ03Q"
            b"7RnMx2cuV2GIEZeuWqC6g2xuH4HPnkYYI6SnRuYwTMy3RoKJBI7Ip5dNipVGtETw/tbJZI8SMx4oza+G+kPl/HCecePyBgjO"
            b"hTK7dwPXPG0vou3Uv2oe3Tuk2mBE8VRuT/vK7dGU4urhYr+fjpzDzfljSaX1N8LAuBi1uYPv/FnS/lbdJ9+zlunNJ+U9F0dq"
            b"5wSPTU9LbR+teQ7bFF4rmP2nfh7XZ9ilZ3C3g9YsKdyS52mT7XuNO52ybszhtueRNugza23Qpbkh078Nc9glwX647fE3CQ7a"
            b"9BFWbKPFU04Xb2t94yvFQn18YHIf2Q72jtjxWDQUhdgOb6dkneHEe30nNys1+cCh4xdKP0m6+rX28zsg7UsbZ+j73d0dOpw0"
            b"q240/nkA34r3dvx86zVt78Unv9AqUH9UF2fFBTj/NHiBR0EzqCY1amVPi0d0P/UD1il9mtzGq4B5ws2iTG6gVU/34CyF9JRm"
            b"6ZqLUETfybm/hHoOVEAPJuKLWP/g/RDfDs7KUaDKh3dWWp7VjskTYI3Yeya/GhwV13fAGLF7Htjl/PefAwvEXgmw3nn+acOr"
            b"dgKVwCjn+fxCKRyscptNu7lcxRRNAC0v+U1pCIRzoi6Qdn6L0g2whr/7dAXhiv8btAuJHuf3/x/Wvyy/Aeaj5SM="
        ),
    }
    return zlib.decompress(base64.b64decode(masks[size]))


def potato_icon():
    global icons
    if icons is None:icons=previews.new()
    if 'mascot' not in icons:
        image=icons.new('mascot')
        image.icon_size=(32,32)
        image.icon_pixels_float=[v for alpha in mascot_alpha(32) for a in (alpha/255,) for v in (.97*a,.97*a,.97*a,a)]
    return icons['mascot'].icon_id


def register():
    bpy.utils.register_class(PM_OT_language)
    bpy.types.UI_MT_button_context_menu.prepend(button_menu)


def unregister():
    global icons
    bpy.types.UI_MT_button_context_menu.remove(button_menu)
    bpy.utils.unregister_class(PM_OT_language)
    if icons is not None:
        previews.remove(icons)
        icons=None


# Labels and commands are kept separate: the menu passes its original
# identifiers, property paths and arguments through unchanged.
_EN=dict(line.split('|',1) for line in """
分组|Group
单击选中整组，双击改名，右键打开菜单|Click to select the group. Double-click to rename. Right-click for menu.
单击展开或收起分组|Click to expand or collapse the group.
单击选中整个分组|Click to select the whole folder
单击显示或隐藏整组|Click to show or hide the group.
单击切换整组，Alt 单击仅此组|Click to toggle the group. Alt-click for this group only.
单击锁定或解锁整组|Click to lock or unlock the group.
单击展开或收起图层属性，有分组时切换全部分组|Click to toggle layer properties, or all groups.
选中组内图层|Select Layers in Group
展开分组|Expand Group
收起分组|Collapse Group
转为合成|Convert to Composition
还原为分组|Restore as Group
只看这个分组|Show This Group Only
显示全部图层|Show All Layers
显示全部|Show all
单击恢复显示全部图层|Click to show all layers.
已转为合成|Converted to composition
已还原为分组|Restored as group
分组里没有图层|The group is empty
分组里有正在使用的摄像机，请先移出|Move the active camera out of the group first
请先显示分组和里面的小组|Show the group and its subgroups first
请先移出刚体图层|Move rigid body layers out first
这个合成还有别处在用，请改用解除预合成|This composition is used elsewhere. Use Unpack instead.
合成里有主集合以外的内容，请先整理|The composition has content outside its main collection
合成里的时间标记会丢失，请先处理|Its timeline markers would be lost. Move them first.
合成图层有自己的变换或动画，请改用解除预合成|This layer has its own transform or animation. Use Unpack instead.
解散分组|Ungroup
展开全部分组|Expand All Groups
收起全部分组|Collapse All Groups
编入新分组|Group Selected Layers
移出分组|Move Out of Group
移入|Move into
有父级的图层请先解除父级|Clear the parent before moving this layer out
已编入|Grouped into
编入新分组 / 移出分组|Group / Move Out of Group
改变图层所在分组|Change a Layer's Group
拖动图层到分组上或分组外|Drag onto or out of a group
不能修改链接的分组|Linked groups cannot be changed
这个分组正被实例引用，请先单独处理|This group is used by an instance
这个分组被多处使用，请先单独处理|This group is used in several places
所选图层不在分组里|The selected layers are not in a group
分组已变更|The group has changed
请先解锁图层|Unlock the layers first
空间路径|Spatial Path
启用自由移动|Enable Free Movement
位置通道已被占用|Location channels already in use
位置偏移|Position Offset
请先解除位置曲线或通道组的静音和锁定|Unmute and unlock the location curves and their groups first
请先对齐有多个关键帧的位置轴|Align location axes with multiple keys first
位置进度|Path Progress
预览范围|Preview Range
四元数旋转|Quaternion Rotation
欧拉旋转|Euler Rotation
轴角旋转|Axis-Angle Rotation
增量四元数旋转|Delta Quaternion Rotation
增量欧拉旋转|Delta Euler Rotation
所选属性没有关键帧|No keyframes on the selected property
请选择有关键帧的图层或属性|Select an animated layer or property
轴角模式不支持自动朝向|Axis-angle mode is unsupported
旋转已锁定|Rotation is locked
请先处理旋转约束|Resolve rotation constraints first
已有旋转动画，请先移除或烘焙|Remove or bake rotation animation first
旋转由驱动控制|Rotation is driven
增量旋转已占用|Delta rotation is already in use
运动路径不完整|Incomplete motion path
图层已锁定|Layer is locked
链接图层不可编辑|Linked layers are read-only
图层使用了 NLA 轨道|Layer uses NLA tracks
链接动作不可编辑|Linked action is read-only
多个对象共用同一动画槽，请先独立化|Shared action slot. Make it single-user first
图层使用了外部驱动|Layer uses an external driver
动画曲线或通道组已锁定|Curve or channel group is locked
动画曲线带有修改器|Curve has modifiers
请先把采样曲线转换为关键帧|Convert samples to keyframes first
链接数据不可编辑|Linked data is read-only
多个对象共用此数据，请先独立化|Shared data. Make it single-user first
数据使用了 NLA 轨道|Data uses NLA tracks
启用空间路径|Enable Spatial Path
每段采用位移最大轴的缓动|Timing follows each segment's dominant axis
显示轨迹|Show Path
隐藏轨迹|Hide Path
自由手柄|Free Handles
对齐手柄|Aligned Handles
直线手柄|Straight Handles
沿路径朝向|Orient Along Path
逐帧烘焙位置|Bake Motion Per Frame
分离成 X / Y / Z|Separate X / Y / Z
还原原始位置动画|Restore Original Location
时间轴|Timeline
数值|Value
速度|Speed
适配|Frame All
智能适配|Auto Fit
曲线显示高度|Graph Height
联调|Link Edits
连续|Continuous
独立手柄|Free Handles
仅看当前曲线|Isolate Active Curve
联调选中手柄|Edit Selected Handles Together
单独调节手柄|Edit Handles Separately
平滑选中衔接点|Smooth Selected Joints
断开选中衔接点|Separate Selected Handles
没有需要调整的中间关键帧|No eligible interior keys to change
请先选择一条曲线|Select a curve first
自动调整曲线高度，保持时间范围。选中一个点看前后两段，选中多个点看选区|Fit the height while keeping the time range. Select one key for both adjacent segments or several for the selected range
曲线显示高度、独显、手柄联调与连续性|Graph height, isolation, linked edits and continuity
只显示当前曲线，再点一次恢复|Show the active curve only. Click again to restore all curves
拖动所选关键帧的同侧手柄，按各段时长同步调整|Drag handles on the same side of selected keys in proportion to each interval
平滑所选中间关键帧，拖动一侧时另一侧跟随|Smooth selected interior keys so the opposite handles follow
分开所选中间关键帧的两侧手柄|Separate the handles on selected interior keys
平滑所选中间关键帧，再点一次分开手柄|Smooth selected interior keys. Click again to separate the handles
返回上级|Back
合成|Composition
图层|Layers
关键帧|Keys
名称|Name
图层名称|Layer
属性值|Value
遮罩|Matte
父级和链接|Parent & Link
父级|Parent
无父级|None
无|None
无遮罩|None
源缺失|Missing
搜索图层|Search Layers
行距|Row
变换|Transform
位置|Position
旋转|Rotation
缩放|Scale
四元数|Quaternion
运动模糊|Motion Blur
图层运动模糊|Layer Motion Blur
单击切换渲染总开关，右键设置快门和采样|Click to toggle render blur. Right-click for shutter and sampling.
单击或拖动切换，需开启渲染总开关|Click or drag to toggle. Requires global motion blur.
逐层运动模糊仅适用于 Cycles|Per-layer motion blur requires Cycles
已设置，使用 Cycles 或 EEVEE 渲染时生效|Set for rendering in Cycles or EEVEE
请先选择可编辑的渲染图层|Select editable render layers first
场景不可编辑|Scene is read-only
快门角度|Shutter Angle
快门起点|Shutter Start
快门居中|Shutter Center
快门终点|Shutter End
运动采样|Motion Samples
时间步数|Time Steps
不透明度|Opacity
增量|Delta
增量位置|Delta Location
增量旋转|Delta Rotation
增量缩放|Delta Scale
可见性|Visibility
材质|Material
基础色|Base Color
原理化 BSDF|Principled BSDF
漫反射粗糙度|Diffuse Roughness
漫射颜色|Diffuse Color
金属度|Metallic
粗糙度|Roughness
透明度|Alpha
自发光颜色|Emission Color
自发光强度|Emission Strength
形态键|Shape Keys
效果|Effects
对象属性|Object Properties
对象数据|Object Data
骨骼|Bones
骨架|Armature
约束|Constraints
几何节点|Geometry Nodes
纹理|Texture
粒子|Particles
摄像机|Camera
灯光|Light
功率|Power
焦距|Focal Length
能量|Energy
视口颜色|Viewport Color
视口显示|Viewport Display
视口禁用|Hide in Viewport
渲染禁用|Hide in Render
强度|Strength
颜色|Color
基础颜色|Base Color
材质节点|Material Nodes
功率|Power
显示大小|Display Size
正交大小|Orthographic Scale
焦距|Focal Length
传感器宽度|Sensor Width
路径|Path
沿路径运动|Follow Path
沿路径运动…|Follow Path…
解除沿路径运动|Detach from Path
开始帧|Start Frame
持续帧数|Duration (Frames)
反向运动|Reverse
跟随切线|Follow Tangent
虚线偏移|Dash Offset
音频波形|Audio Waveform
虚线|Dashes
添加虚线|Add Dashes
编辑虚线|Edit Dashes
移除虚线|Remove Dashes
线段长度|Dash Length
间隔|Gap
描边半径|Stroke Radius
半径|Radius
起点|Start
终点|End
系数|Factor
距离|Distance
厚度|Thickness
数量|Count
级别|Level
偏移|Offset
宽度|Width
高度|Height
尺寸|Size
文字|Text
自定义属性|Custom Properties
自定义|Custom
图层标记|Layer Marker
图层颜色|Label Color
选择同色图层|Select Same
恢复默认颜色|Reset Color
开关|Switches
隐藏害羞图层|Hide Shy Layers
显示害羞图层|Show Shy Layers
害羞图层|Shy Layer
害羞分组|Shy Group
单击标记或取消整组，表头控制隐藏|Click to mark or unmark the group; the header button hides it.
取消害羞|Unshy
排列|Arrange
置顶|Bring to Front
上移一层|Bring Forward
下移一层|Send Backward
置底|Send to Back
删除图层|Delete Layers
关键帧速度|Keyframe Velocity
关键帧速度…|Keyframe Velocity…
关键帧对齐|Align Keys
对齐到播放头|Align to Playhead
对齐到最早帧|Align to Earliest
对齐到最晚帧|Align to Latest
均匀分布|Distribute Evenly
复制图层|Copy Layers
剪切图层|Cut Layers
粘贴图层|Paste Layers
原位复制图层|Duplicate Layers
请先复制图层|Copy layers first
请同时选中子级再剪切|Include child layers before cutting
请排除隐藏行或刚体|Exclude hidden rows or rigid bodies
单位/秒|units/s
入速度|Incoming Speed
出速度|Outgoing Speed
影响力|Influence
已修改 / 表达式 / 所选属性|Modified / Expressions / Selected
效果属性|Effects
双击时间轴关键帧|Double-click Timeline Key
图层上移 / 下移|Bring Forward / Send Backward
图层置顶 / 置底|Bring to Front / Send to Back
删除标记、关键帧或图层|Delete Markers, Keys or Layers
保留效果并解锁变换|Keep Effect and Unlock Transform
显示|Show
隐藏|Hide
解锁|Unlock
锁定|Lock
独显所选图层|Solo Selected
清除独显|Clear Solo
展开变换|Show Transform
收起变换|Collapse Transform
取消修剪|Clear Layer Trim
重置工作区范围|Reset Work Area
停用预览范围|Disable Preview Range
启用预览范围|Enable Preview Range
请先恢复遮罩层可见性|Restore matte visibility first
标记已锁定|Markers are locked
标记不可编辑|Markers are read-only
保留摄像机标记和锁定的标记|Camera and locked markers are protected
标记|Marker
播放|Playback
开始|Start
结束|End
九宫格锚点|Set Anchor
请在物体模式下选择网格或曲线|Select a mesh or curve in Object Mode
请检查子级锁定或顶点父级|Check child locks or vertex parenting
修改器可能依赖原点，未移动|Origin-dependent modifier detected
驱动变换暂不支持移动原点|Driven transforms are unsupported
请先关闭空间路径自动朝向|Disable path orientation first
增量旋转或缩放动画暂不支持补偿|Animated delta rotation or scale is unsupported
多层动画暂不支持移动原点|Layered animation is unsupported
空间路径叠加旋转缩放动画暂不支持补偿|Path with animated rotation or scale is unsupported
增量位置已有动画，无法安全补偿|Delta location already has animation
动画跨度超过两万帧|Animation exceeds 20000 frames
无法准确定位原点，已取消|Origin placement cancelled due to precision
当前缩放不可逆，无法移动原点|Cannot move origin at singular scale
请检查锚点锁定、约束或关联图层|Check anchor locks, constraints and linked layers
请检查图层锁定、约束或父级|Check layer locks, constraints and parenting
目标通道至少需要两个关键帧|Target channel needs at least two keys
该通道只有一帧，没有缓动曲线|No easing curve on a single key
三维锚点|3D Anchor
锚点   单击定位 · 拖动橙色圆环 · Ctrl 吸附顶点 · Esc 取消|Anchor   Click to place · Drag orange ring · Ctrl snap to vertex · Esc cancel
请先停止播放并退出独显或局部视图|Stop playback and exit solo or local view first
请先打开三维视图|Open a 3D viewport first
前视|Front
顶视|Top
侧视|Side
时间|Time
转到入点|Go to In
转到出点|Go to Out
入点移至播放头|Move In to Playhead
出点移至播放头|Move Out to Playhead
修剪入点|Trim In
修剪出点|Trim Out
分割图层|Split Layer
标签|Markers
编辑此标记|Edit Marker
删除此标记|Delete Marker
删除选中标记|Delete Selected Markers
添加标记|Add Marker
编辑当前帧标记|Edit Current Marker
删除当前帧标记|Delete Current Marker
关键帧属性|Animated Properties
全部时间|Full Range
图层工作区|Layer Work Area
创建|Create
移除滑块控制器|Remove Slider Control
控制器不可编辑|Slider is read-only
请先解除控制器动画或驱动|Remove slider animation or drivers first
控制器仍被引用，请先解除绑定|Unlink the slider before removing it
控制空对象|Null
滑块控制器|Slider Control
居中锚点|Center Anchor
打开预合成|Open Precomp
解除预合成|Unpack Precomp
预合成|Pre-compose
反选|Invert Selection
选择子级|Select Children
重命名|Rename
预合成所选图层|Pre-compose Layers
新建控制空对象|New Null
合并全部维度|Join All Dimensions
恢复精简灯光属性|Compact Light Controls
显示灯光全部变换|All Light Transforms
仅动画图层|Animated Layers Only
收起全部|Collapse All
设置父级|Set Parent
批量错帧|Stagger Layers
编辑标记|Edit Marker
添加标记…|Add Marker…
编辑标记…|Edit Marker…
添加或编辑标记|Add or edit marker
Shift 8   ·   小键盘 *|Shift 8   ·   Numpad *
切换工作区|Toggle Work Area
显示全部时间|Show Full Range
清除图层独显|Clear Layer Solo
行距和列宽|Row & Column Sizes
快捷键|Shortcuts
紧凑|Compact
默认|Default
舒适|Comfortable
宽松|Loose
加宽|Wide
最大|Max
数值间距|Spacing
重置行距和列宽|Reset Layout
标准|Standard
自动|Auto
只复制缓动曲线|Copy Easing Only
只粘贴缓动曲线|Paste Easing Only
只复制数值|Copy Values Only
只粘贴数值|Paste Values Only
复制关键帧|Copy Keys
复制选中属性的关键帧|Copy Property Keys
复制所选图层的关键帧|Copy Layer Keys
粘贴回原图层|Paste to Layers
粘贴到播放头|Paste at Playhead
偏移粘贴|Paste with Offset
粘贴并替换同帧|Paste and Replace
关键帧时间反转|Reverse Keyframes
上一段|Previous Segment
下一段|Next Segment
线性|Linear
保持|Hold
缓动|Easy Ease
末端单峰|Late Peak
快出|Fast Out
慢出|Slow Out
弹跳|Bounce
弹性|Elastic
反转缓动|Reverse Easing
批量粘贴|Batch Paste
删除关键帧|Delete Keys
删除当前帧关键帧|Delete Current Key
添加关键帧|Add Keyframe
分离维度|Separate Dimensions
合并维度|Join Dimensions
连续手柄（对齐切线）|Continuous Handles
连续速度（出速跟随入速）|Continuous Speed
旁边那段没有动，这里连不上|The next segment stands still
数值曲线|Value Graph
速度曲线|Speed Graph
自动适配高度|Auto Fit Height
悬停显示曲线数值|Show Curve Tooltips
统一各轴缓动|Match Easing Across Axes
各轴缓动已经一致|All axes already share the same easing
曲线太多，只显示前面一部分，可以少选几层或单独点属性|Too many curves; showing the first ones. Select fewer layers or a single property.
适配所选关键帧|Frame Selected
返回时间轴|Back to Timeline
曲线|Curve
影响|Influence
重置|Reset
角度|Angle
峰值|Peak
拖圆点移帧|Drag dot to retime
帧|f
绑定到|Link to
请拖动分隔线扩大时间线|Enlarge the Timeline
关键帧在可见范围外，可用「图层 → 适配」|Keys outside view. Use Layers > Frame All.
上级合成|Parent Comps
下级合成|Child Comps
当前合成|Current Comp
新建合成|New Composition
合成设置|Composition Settings
合成范围裁到工作区|Trim Comp to Work Area
添加为合成图层|Add as Comp Layer
合成层级|Composition Tree
切换场景|Switch Scene
返回|Back
进入|Open
选择遮罩层|Choose Matte
交集|Intersect
并集|Union
差集|Difference
启用遮罩|Enable Matte
停用遮罩|Disable Matte
移除遮罩|Remove Matte
显示遮罩源|Show Matte Source
隐藏遮罩源|Hide Matte Source
恢复本层可见性|Restore Visibility
动画预设|Animation Presets
上下浮动|Float
三维环绕|Orbit
位置抖动|Shake
呼吸缩放|Breathe
定格抽帧|Posterize
左右摆动|Sway
延迟|Delay
弹跳衰减|Damped Bounce
往返循环|Ping-Pong
循环播放|Loop
扭曲|Twist
持续旋转|Spin
持续自转|Self Rotation
挤出厚度|Extrude
正弦起伏|Sine
波浪|Wave
添加三维效果|Add 3D Effect
滑块|Slider
线框|Wireframe
缓入缓出|Ease In / Out
编辑表达式|Edit Expression
表达式|Expression
属性表达式|Expression
解除|Unlink
解除绑定 / 移除表达式|Unlink / Remove Expression
透明度闪烁|Flicker Opacity
递增循环|Offset Loop
重复排列|Array
闪烁|Flicker
随机摆动|Wiggle
预设|Presets
圆角|Bevel
停用表达式|Disable Expression
启用表达式|Enable Expression
显示结果曲线|Show Result
隐藏结果曲线|Hide Result
拖到属性或图层|Drag to a property or layer
插入表达式|Insert Expression
表达式结果|Result
当前场景没有对应数据|No matching data
当前区间无法采样此表达式|Cannot sample this expression
当前值|Current
字符数|Characters
长度|Length
未应用，请检查公式|Not applied. Check formula.
无法预览外部驱动|No preview for external driver
不支持此驱动的预览|Preview unavailable
重命名图层|Rename Layer
确定|OK
新增|New
编辑图层标记|Edit Layer Marker
添加图层标记|Add Layer Marker
开始帧|Start Frame
结束帧|End Frame
帧率|Frame Rate
间隔帧数|Frame Offset
按名称依次偏移选中对象及动画|Stagger selected objects and keys by name
数值列位置 / 数值间距|Value Column / Spacing
拖动分隔线 / 右键表头|Drag divider / Right-click header
搜索图层 / 调整行距|Search / Row Height
上下翻图层 / 左右移动时间|Scroll Layers / Time
以鼠标为中心缩放时间|Zoom Time at Pointer
曲线上下移动 / 纵向缩放|Curves: Scroll / Zoom Values
左栏|Left
滚轮|Wheel
时间轴 / 数值 / 速度|Timeline / Value / Speed
切换曲线编辑器|Toggle Graph Editor
独显图层 / 仅此层|Solo / Solo Only
点击圆点|Click dot
点击|Click
点击表头圆点|Click header dot
独显属性 / 叠加显示|Isolate / Add Property
加|Add
插入属性关键帧|Insert Property Keys
新建合成 / 合成设置|New Comp / Settings
保持动画时长|Preserve Animation Timing
同意一起修改|Change Them Too
先勾选「同意一起修改」，或取消勾选「保持动画时长」|Tick Change Them Too, or turn off Preserve Animation Timing
动画曲线已锁定，请先解锁|Unlock these curves first
链接的数据不能修改|Linked data cannot be changed
请先把采样曲线转为关键帧|Convert sampled curves to keys first
粒子和模拟|particles and simulations
视频和序列贴图|video textures
几何节点里的帧号|frame numbers in geometry nodes
序列里的场景和图片序列|scenes and image sequences in the sequencer
平滑修改器（有轻微误差）|smooth modifiers (nearly exact)
旧版噪波修改器（有轻微误差）|legacy noise modifiers (nearly exact)
换算后超出了可用的帧范围|Out of the frame range
层级 / 最近关联的合成|Tree / Recent Comp
上一场景 / 下一场景|Previous / Next Scene
进入合成 / 重命名|Open Comp / Rename
双击合成层|Double-click comp
双击图标或时间条|Double-click icon or bar
双击名字|Double-click name
双击|Double-click
展开 / 收起动画属性|Toggle Animated Properties
未选图层时作用于全部|All if none selected
连续选择 / 逐项选择图层|Range / Toggle Layers
匀速 → 缓动 → 平滑经过|Linear → Ease → Auto Bezier
点击关键帧|Click Key
全选图层或当前关键帧 / 取消选择|Select All / Deselect
移动多层 / 同步修剪|Move / Trim Layers
框选后拖动条身 / 两端|Box select, drag body / ends
修剪选中层到播放头|Trim to Playhead
复制 / 粘贴关键帧|Copy / Paste Keys
只复制 / 粘贴缓动曲线|Copy / Paste Easing
只复制 / 粘贴数值|Copy / Paste Values
贴到别的图层|Paste to Other Layers
选中目标图层再粘贴，多层按列表顺序对应|Select the target layers, matched in list order
等比例伸缩选中帧|Scale Selected Keys
拖动首帧或尾帧|Drag first or last key
创建居中锚点|Center Anchor
移动选中帧|Nudge Keys
移动播放头|Move Playhead
移|Move
上一个 / 下一个关键帧或标记|Previous / Next Key or Marker
吸附播放头 / 精细调整数值|Snap / Fine Control
切换曲线连续性|Toggle Continuity
双击中间关键帧|Double-click interior key
曲线移动 / 限制方向|Move / Constrain
或|or
曲线点吸附：水平、垂直、别的点、刻度|Snap Points: Level, Upright, Points, Ruler
曲线点精调 / 只吸附时间|Fine Points / Snap Time Only
拖动中按 Alt / Ctrl|Alt / Ctrl While Dragging
Shift 拖动|Shift Drag
上下左右拖动画面|Pan Layers and Time
左右拉时间长短 / 上下拉行高|Stretch Time / Row Height
按住 Ctrl 中键|Ctrl MMB Drag
按住中键|MMB Drag
曲线平移 / 缩放|Pan / Zoom
中键|MMB
适配选区 / 全部时间|Frame Selection / All
以播放头为中心缩放|Zoom at Playhead
缓动 / 删除|Ease / Delete
删除|Delete
拖动|Drag
层|layers
标尺显示纯帧数|Frame Numbers on Ruler
时间码|Timecode
纯帧数|Frames
打开工程时自动启用|Auto-Open on File Load
按时间轴图层顺序依次偏移选中图层|Stagger selected layers in timeline order
倒序|Reverse Order
仅错开关键帧（不动出入点）|Keys Only (Keep In/Out)
强制清除出入点|Force Clear In/Out
单击显示或隐藏图层，拖过多行批量切换|Click to show or hide. Drag across rows to apply.
独显|Solo
单击切换，Alt 单击仅此层，拖动可多选|Click to toggle. Alt-click for this layer only. Drag across rows.
单击锁定或解锁，拖过多行批量切换|Click to lock or unlock. Drag across rows to apply.
单击标记，拖过多行批量设置，表头控制隐藏|Click or drag to mark layers. Hide them from the header.
单击恢复其他图层的显示|Click to restore the other layers.
单击隐藏或显示已标记的图层|Click to show or hide marked layers.
展开或收起全部|Expand or Collapse All
单击切换当前列表的图层属性|Click to toggle properties for the current list.
图层属性|Layer Properties
单击展开或收起图层|Click to expand or collapse the layer.
颜色标签|Color Label
单击选择图层颜色|Click to choose a layer color.
关键帧秒表|Keyframe Stopwatch
单击增删当前帧，拖动批量打帧，Alt 单击编辑或切换表达式|Click to toggle a key. Drag to key rows. Alt-click for expressions.
当前帧关键帧|Keyframe
单击添加或删除，拖过多行批量添加|Click to add or remove. Drag across rows to add keys.
通道关键帧|Channel Key
单击增删当前帧，Alt 单击编辑或切换表达式|Click to toggle a key. Alt-click for expressions.
属性关键帧|Property Key
单击为当前属性打帧|Click to key this property.
上一个关键帧|Previous Key
单击跳到此属性的上一个关键帧|Click to jump to the previous key on this property.
下一个关键帧|Next Key
单击跳到此属性的下一个关键帧|Click to jump to the next key on this property.
表达式链接|Expression Link
单击编辑，拖到其他属性建立绑定，右键打开菜单|Click to edit. Drag to another property to link. Right-click for options.
表达式编辑器|Expression Editor
单击展开或收起表达式|Click to expand or collapse the editor.
父级链接|Parent Link
单击选择父级，或拖到目标图层|Click to choose a parent or drag to a layer.
遮罩链接|Matte Link
单击选择遮罩，或拖到目标图层|Click to pick a matte or drag to a layer.
遮罩模式|Matte Mode
单击打开遮罩选项|Click for matte options.
等比缩放|Uniform Scale
单击切换各维度的联动|Click to link or unlink scale dimensions.
单击将各维度分开显示|Click to display each dimension separately.
单击将各维度合并显示|Click to display dimensions together.
属性曲线|Property Curve
单击选择属性和关键帧，右键打开属性菜单|Click to select the property and keys. Right-click for options.
动画通道|Animation Channel
单击选择通道和关键帧，右键打开菜单|Click to select the channel and keys. Right-click for options.
单击或右键打开设置，拖动调整行距|Click for settings or drag to resize rows.
变换属性|Transform Properties
单击展开或收起变换|Click to expand or collapse transforms.
增量变换|Delta Transforms
单击展开或收起增量变换|Click to expand or collapse delta transforms.
属性组|Property Group
单击展开或收起这一组|Click to expand or collapse this group.
清空搜索|Clear Search
单击取消当前筛选词|Click to remove the current search.
当前时间|Current Time
单击切换时间码和帧数，右键打开设置|Click to toggle timecode and frames. Right-click for settings.
时间轴 · 查看图层与关键帧（1）|Timeline · View layers and keys (1)
数值曲线 · 编辑属性值随时间的变化（2）|Value Graph · Edit values over time (2)
速度曲线 · 调整关键帧之间的速度（3）|Speed Graph · Adjust speed between keys (3)
有选中的关键帧就只适配它们，没选就适配整条曲线（F）|Frame selected keyframes, or the whole curve if none are selected (F)
显示全部时间（Home）|Show all time (Home)
返回上级合成|Return to the parent composition
合成 · 创建、切换或设置合成|Composition · Create, switch or edit compositions
图层 · 编辑图层、显示和时间范围|Layer · Edit layers, visibility and timing
关键帧 · 复制、对齐和调整缓动|Keyframe · Copy, align and adjust easing
行距和列宽 · 调整行高与数值间距|Layout · Adjust row height and value spacing
查看快捷键（Shift /）|Show shortcuts (Shift /)
单击打开或关闭 PotatoKey，右键切换语言|Click to open or close PotatoKey. Right-click for language.
自动打帧已开启|Auto Keying enabled
操作已取消，请重试|Action cancelled. Please try again.
连续出错，请重新打开 PotatoKey|Repeated errors. Please reopen PotatoKey.
当前没有独显图层|No solo layers
当前没有分离的维度|No separated dimensions
请选择有动画的通道|Select an animated channel
没有相邻曲线段|No adjacent segment
至少选 2 个图层|Select at least two layers
请先选择图层|Select a layer first
请先选择关键帧|Select keyframes first
请先复制关键帧|Copy keyframes first
请先复制缓动曲线|Copy easing first
选区没有匹配的动画段|No matching segments in selection
请先复制数值|Copy values first
请先选择关键帧、有动画的属性或图层|Select keys or animated layers
请选择至少两个时间点|Select two or more times
均匀分布至少需要三个时间点|Select at least three times
请选择同一属性的一个关键帧|Select one key on one property
请从一条属性复制，可同时粘贴到多条属性|Copy from one property
请选择已有的目标关键帧|Select existing destination keys
请先选中一段曲线|Select a curve segment
请先解锁图层，并排除链接或跨场景共用的对象|Select unlocked local layers
请先退出独显或局部视图|Exit solo or local view
请停止播放、退出独显并回到物体模式|Stop playback and solo in Object Mode
请停止播放并回到物体模式|Stop playback and use Object Mode
播放头必须位于每个所选图层的入点之后、出点以内|Move playhead inside each layer
请将播放头放在整数帧|Move to a whole frame
目标维度不匹配，请先分离维度再复制数值|Separate dimensions before copying values
请在未绑定的维度上打帧|Key an unlinked dimension
标记已改变，请重新选择|Marker changed. Reselect it.
视图|View
播放 / 停止|Play / Stop
暂停播放|Pause Playback
左键单击时间线|Left-click the timeline
跳到入点 / 出点|Go to In / Out
预览范围起点 / 终点|Set Preview Start / End
预览所选图层范围|Preview Active Layer Range
小键盘 *|Numpad *
上一帧 / 下一帧|Previous / Next Frame
缓入|Ease In
缓出|Ease Out
移动入点 / 出点到播放头|Move In / Out to Playhead
取消选择|Deselect
逐级取消（关闭请点 PotatoKey）|Cancel in Steps (Click PotatoKey to Close)
变换与排列|Transform and Arrange
图层显示|Layer Display
时间与标记|Time and Markers
对齐与分布|Align and Distribute
更多复制与粘贴|More Copy and Paste Options
曲线与缓动|Curves and Easing
关键帧已在目标位置|Keys already in place
请先选中关键帧|Select keyframes first
单击打开颜色选择器|Click to open the color picker.
单击添加或移除虚线|Click to add or remove dashes.
拖到图层或属性以引用它|Drag to a layer or property to reference it.
会重叠或越过其他关键帧，请调整选区|Would cross or overlap other keys
时间反转会越过未选的关键帧，请扩大选区|Include intervening keys
请选中连续的源关键帧|Select consecutive source keys
请选中连续的目标关键帧|Select consecutive target keys
请选择相同数量的目标帧，或只复制一个数值|Match key counts or copy one value
源曲线和目标曲线的段数不一致|Match the number of segments
该通道只有一帧，没有缓动曲线|A single key has no easing
目标通道至少需要两个关键帧|Target needs at least two keys
请先解锁并启用动画通道|Unlock and enable the channel first
无颜色|No Color
分组显示|Group Visibility
分组颜色|Group Color
删除分组|Delete Group
剪切分组|Cut Group
复制分组|Copy Group
原位复制分组|Duplicate Group in Place
新建分组|New Group
取消独显|Unsolo
分组入点|Group In
分组出点|Group Out
拖动修剪整组的开头|Drag to trim the start of the group.
拖动修剪整组的结尾|Drag to trim the end of the group.
左右拖动整组，拖两端改长度|Drag to move the group. Drag an end to trim it.
单击选中整组，双击改名，上下拖改顺序，右键打开菜单|Click to select, double-click to rename, drag to reorder. Right-click for more.
不能把分组放进自己里面|A group cannot go inside itself
分组里还有没显示的图层，没有删除|The group still holds hidden layers. Not deleted.
个图层没有完全跟着动|layers did not fully follow
条属性目标图层用不上，已跳过|channels do not fit the target and were skipped
找不到原图层，请选择要粘贴到的图层|Source layer is gone. Select a target layer
目标图层没有这个属性|The target layer lacks this property
目标通道已有表达式|The target channel has an expression
两个图层共用同一份数据|Both layers share this data
复制了|Copied keys of
个图层的关键帧，请选择|layers. Select
个图层再粘贴|layers, then paste
个图层整段在播放头另一边，没有修剪|layers lie wholly past the playhead and were not trimmed
请在物体模式切换独显|Switch solo in Object Mode
移动整组 / 改整组长度|Move Group / Trim Group
拖动分组条身 / 两端|Drag Group Strip / Ends
已加到|Added to
个图层|layers
个不支持此效果|do not support this effect
个图层没有移动|layers did not move
曲线库无法写入|Cannot save the curve shelf
修改效果|Edit Effect
开关效果|Toggle Effect
添加效果|Add Effect
快捷搜索效果|Quick Effect Search
加到所有选中的图层|Add to every selected layer
添加效果，Shift 空格打开快捷搜索|Add an effect. Shift Space opens quick search.
这个图层不能使用此效果|This layer cannot use this effect
这个参数不能打关键帧|This setting cannot be keyed
插帧失败|Could not insert a key
收起更多参数|Fewer Settings
更多参数|More Settings
不使用|None
未选择|None
整个效果恢复默认|Reset Effect
恢复默认值|Reset to Default
删除效果|Delete Effect
停用效果|Disable Effect
启用效果|Enable Effect
上移|Move Up
下移|Move Down
调整效果顺序|Reorder Effects
合成、灯光、摄像机和空对象不能加效果|Compositions, lights, cameras and nulls cannot have effects
这个 Blender 版本里没有此效果|This Blender version does not have this effect
节点组已改变，请重新搜索|The node group changed. Search again.
效果已改变，请重新选择|The effect changed. Select it again.
这个选项不能用在这里|This option cannot be used here
没有找到，换个词试试|Nothing found. Try another word.
没有可选的内容|Nothing to choose from
效果开关|Effect Switch
单击展开或收起参数，右键调整顺序或删除|Click to show or hide settings. Right-click to reorder or delete.
单击启用或停用这个效果|Click to enable or disable this effect.
标准缓动|Standard
快出慢收|Fast Out
慢出快收|Fast In
中段爆发|Mid Burst
柔和减速|Soft Out
柔和加速|Soft In
冲过再回|Overshoot
先退再冲|Anticipate
匀速|Linear
曲线数值无效|Invalid curve values
请输入四个数，例如 0.28, 0, 0, 1|Enter four numbers, e.g. 0.28, 0, 0, 1
请先选中一段曲线两头的关键帧|Select the keys at both ends of a segment
这一段不是贝塞尔曲线，不能存|This segment is not a Bezier curve
请先选中关键帧，再点应用|Select keyframes, then click Apply
请先启用路径的自由移动|Enable free move for the path first
位置由表达式控制|Location is driven by an expression
位置曲线已锁定|Location curve is locked
至少选 2 个图层，或同一层的 2 条属性|Select 2 layers, or 2 properties of one layer
空对象|Null
图层在镜头后面，请先把它移到镜头前|The layer is behind the camera. Move it in front first.
请回到物体模式|Return to Object Mode
图层已在目标位置|Layers already in place
场景里还没有活动摄像机|The scene has no active camera
选中的图层还没有关键帧|The selected layers have no keyframes
关键帧错帧|Stagger Keys
均分至少选 3 个图层|Select at least 3 layers to distribute
均分图层|Distribute Layers
对齐图层|Align Layers
世界|World
基准|Ref
原点|Origin
选区|Selection
居中|Center
等距|Gaps
水平|Horiz.
垂直|Vert.
远近|Depth
最近|Near
最远|Far
左侧|Left
右侧|Right
前侧|Front
后侧|Back
底部|Base
顶部|Top
三轴居中|Center XYZ
效果预览|Preview
位置轴已锁定|Position axis locked
父级变换不可逆|Parent transform is not invertible
请先取消选择活动摄像机|Deselect the active camera first
请先取消选择基准物体的父级|Deselect the reference parent first
没有活动摄像机，请切换到世界|No active camera. Switch to World.
画面基准需要摄像机|Frame alignment needs a camera
无法等距排列，请检查物体范围|Cannot evenly space these bounds
画面|Frame
所选整体|Selection
最后选中|Active
世界原点|World Origin
镜头|Camera
左对齐|Align Left
水平居中|Center Horizontally
右对齐|Align Right
正中心|Center
顶对齐|Align Top
垂直居中|Center Vertically
底对齐|Align Bottom
靠前对齐（纵深）|Align Front (Depth)
纵深居中|Center in Depth
靠后对齐（纵深）|Align Back (Depth)
水平均分|Distribute Horizontally
垂直均分|Distribute Vertically
起点都对到播放头|Start all at the playhead
往下依次延后|Later down the list
往上依次延后|Later up the list
随机错开|Stagger randomly
一个空对象绑定所选图层|One Null for Selected
每个图层各绑一个空对象|One Null per Layer
每层各绑一个空对象|One Null per Layer
新建空对象并绑定|New Null, Parented
对齐到|Align to
方向|View
错帧|Stagger
只动关键帧|Keys only
曲线库|Curves
对齐与错帧|Align and Stagger
对齐|Align
选中关键帧后点一条曲线就套上|Select keys, then click a curve to apply it
只移动关键帧，图层条不动|Move keyframes only. Layer bars stay.
选中关键帧时，错帧只动选中的关键帧|With keys selected, only those keys move
拖动手柄，Shift 吸附整格|Drag the handle. Shift snaps to the grid.
点一下可以直接输入四个数|Click to type four numbers
套用|Apply
把这条曲线套到选中的关键帧|Apply this curve to the selected keys
读取|Read
从选中的关键帧读出曲线|Read the curve from the selected keys
存入|Save
把这条曲线存进右边|Save this curve to the shelf
把左边的曲线存进来|Save the curve on the left here
单击套用，右键改名、覆盖或删除|Click to apply. Right-click to rename, replace or delete.
间隔多少帧，左右拖或点一下输入|Frames between items. Drag, or click to type.
先选图层|Select layers first
改名|Rename
用左边的曲线覆盖|Replace with Current Curve
删除这条曲线|Delete Curve
往前移|Move Earlier
往后移|Move Later
曲线库 · 存放和套用常用曲线（C）|Curves · Store and apply your easing (C)
对齐、错帧、绑定空对象（D）|Align, stagger and bind nulls (D)
缓起缓停|Ease
快起慢停|Fast to Slow
慢起快停|Slow to Fast
中间急冲|Middle Rush
急起缓停|Burst, Soft Stop
缓起急停|Soft Start, Snap
贴着画面的边和中心|Edges and centre of the picture
选中的图层之间|Among Selected
以它们合起来的范围为准|Within their shared bounds
最后选中的图层|Last Selected
白框那个不动，其他的过来对它|The outlined one stays put
场景的正中心|Centre of the scene
对齐起点|Same Start
从上往下|Top Down
从下往上|Bottom Up
随机|Random
共用一个|Shared
每层各一个|One Each
起步|Start
已停用|Disabled
不渲染|Not Rendered
停用分组|Disable Group
启用分组|Enable Group
渲染时隐藏|Hide in Renders
渲染时显示|Show in Renders
这是合成的主集合，不能单独处理|This is the composition's main collection
到达|End
储存|Save
应用|Apply
撤销|Undo
已删除|Deleted
顶边|Top
底边|Bottom
左边|Left
右边|Right
左右居中|Center X
正中间|Center
上下居中|Center Y
左右间距相等|Even Gaps X
上下间距相等|Even Gaps Y
对齐到哪里|Align to
离镜头远近|Distance to camera
跟最近的|Nearest
取中间|Middle
跟最远的|Farthest
每层间隔|Offset per layer
移动整个图层|Move Layers
只移动关键帧|Move Keys Only
拍一张快照|Take a snapshot
看快照|Snapshots
导出当前画面|Export this picture
设置|Settings
在设置里给数字键 1–9 选常用效果|Assign effects to keys 1–9 in Settings
数字键|Key
从数字键移除|Remove from Number Key
隐藏这个效果|Hide This Effect
效果搜索设置|Effect Search Settings
快照位置|Snapshot Folder
快照用完整分辨率|Full Resolution Snapshots
备份设置|Backup
导出|Export
导入|Import
恢复默认|Restore Defaults
数字键 1–9|Number Keys 1–9
隐藏的效果，点一下恢复|Hidden effects. Click to show again.
这不是效果搜索的设置文件|This is not an effect search settings file
对齐 · 摄像机画面或世界 XYZ 轴（D）|Align · Camera or world XYZ (D)
错帧 · 让图层依次先后开始|Stagger · Start layers one after another
空对象 · 新建并绑定所选图层|Null · New null for the selected layers
搜索效果|Search effects
曲线|Curves
速度曲线|Speed Graph
展开 / 收起右侧栏|Show / Hide Sidebar
保存当前画面为 PNG…|Save Picture as PNG…
复制当前画面|Copy Picture
画面已复制|Picture copied
请先打开一个三维视图|Open a 3D view first
这张快照被别的软件改过，读不出来|This snapshot was changed by another app and cannot be read
把三维视图拉大一点，才放得下快照窗口|Enlarge the 3D view to fit the snapshot window
快照|Snapshot
现在|Now
还没有快照，点搜索条上的相机拍一张|No snapshots yet. Click the camera on the search bar.
第|Frame
跳到这一帧|Go to Frame
文字动画|Text Animation
源文本|Source Text
动画|Animate
添加|Add
高级|Advanced
更多选项|More Options
路径选项|Path Options
停用|Turn Off
启用|Turn On
复制一份|Duplicate
移除全部文字动画|Remove All Text Animation
删除这个属性|Remove This Property
添加文字动画|Add Text Animation
开关文字动画|Toggle Text Animation
源文本关键帧|Source Text Key
移除文字动画|Remove Text Animation
删除属性|Remove Property
复制文字动画|Duplicate Text Animation
调整顺序|Reorder
删除文字动画|Delete Text Animation
修改表达式|Edit Expression
正方形|Square
上斜坡|Ramp Up
下斜坡|Ramp Down
三角形|Triangle
圆形|Round
平滑|Smooth
字符|Characters
不包含空格的字符|Characters Excluding Spaces
词|Words
行|Lines
相加|Add
相减|Subtract
相交|Intersect
最小值|Min
最大值|Max
差值|Difference
百分比|Percentage
索引|Index
全部|All
之前和之后|Before & After
之前|Before
之后|After
保留大小写及数字|Preserve Case & Digits
完整的 Unicode|Full Unicode
中心|Center
填充在描边之上|Fill Over Stroke
描边在填充之上|Stroke Over Fill
文字动画只能加在文字图层上|Text animation needs a text layer
请先退出文字编辑|Leave text editing first
动画制作工具已改变，请重试|The animator changed. Try again.
单击展开或使用，右键复制、重命名或删除|Click to open or use. Right-click to duplicate, rename or delete.
复制|Copy
存为 PNG…|Save as PNG…
""".strip().splitlines())

for key,val in zip(
        '珊瑚红 杏橙 金黄 黄绿 薄荷绿 湖蓝 天蓝 蓝紫 淡紫 玫瑰粉 浅棕 银灰 红色 黄色 水蓝 粉色 薰衣草 桃色 海沫绿 蓝色 绿色 紫色 橙色 棕色 品红 青色 砂岩色 深绿'.split(),
        'Coral Apricot Gold Lime Mint Teal Sky Violet Lilac Rose Tan Silver Red Yellow Aqua Pink Lavender Peach Seafoam Blue Green Purple Orange Brown Fuchsia Cyan Sandstone Pine'.split()):
    _EN[key]=val

_HAN=re.compile(r'[\u3400-\u9fff]+')

@lru_cache(maxsize=1024)
def english(label):
    if label in _EN:return _EN[label]
    if not _HAN.search(label):return label
    if '    ' in label:
        return ''.join(part if part.isspace() else english(part) for part in re.split(r'( {4,})',label))
    count=re.match(r'\d+ ',label)
    if count and label[count.end():] in _EN:return count[0]+_EN[label[count.end():]]
    if label.startswith('粘贴关键帧（'):
        return 'Paste Keys ('+label.partition('（')[2].split(' ')[0]+')'
    if label.endswith('…'):return english(label[:-1])+'…'
    return _HAN.sub(lambda m:_EN.get(m[0],m[0]),label)


def native(label):
    code=current(bpy.context)
    if code=='SPUD':return '🥔'
    return english(label) if code=='EN' else label

