<div align="center">

<img src="assets/banner.webp" alt="PotatoKey" width="760" />

# PotatoKey

**把 After Effects 的时间线和关键帧手感搬进 Blender。**  
*An After Effects-style timeline, speed graph, and motion workflow inside Blender.*

[中文说明](#中文说明) · [English](#english) · [官网下载 (国内直连)](https://potatomotion.cn/plugins) · [GitHub Releases](https://github.com/potatomotion/PotatoKey/releases/latest) · [反馈 Bug / 提建议](https://github.com/potatomotion/PotatoKey/issues)

</div>

---

## 中文说明

习惯了 After Effects 的时间线和速度曲线，一进 Blender 就觉得 K 帧别扭？**PotatoKey** 直接在 Blender 里做了一套贴近 AE 习惯的时间线工作流，完全免费。

> **已开源**：完整源代码就在这个仓库里，采用 [GPL-3.0-or-later](LICENSE) 协议。只想用插件的话，直接下载安装包就行。

### 下载与安装

- **国内推荐（直连秒下）**：前往官网下载 → **[potatomotion.cn/plugins](https://potatomotion.cn/plugins)**
- **GitHub 备用下载**：前往 **[Releases 页面](https://github.com/potatomotion/PotatoKey/releases/latest)** 下载最新版安装包
- **Blender 5.3 或更高版本**。Windows 使用安装程序。Apple Silicon Mac 可[本地构建离线安装器或手动安装 ZIP](potatokey-setup/macos/README.md)。自动更新仅支持 Windows。

**第一次使用（Windows）：**
1. 保存好当前工程并关闭 Blender。
2. 运行安装程序，点击 **「安装」**。
3. 打开 Blender，将任意编辑器切换到 **「时间线（Timeline）」**，点击顶栏的 **PotatoKey** 按钮即可打开（再点一次关闭）。
4. 右键 **PotatoKey** 按钮可切换中英文或检查更新。

> **Windows 提示「未知发布者」？**  
> 插件免费发布，目前未购买商业代码签名证书，Windows SmartScreen 可能会弹出提示。点击 **「更多信息」→「仍要运行」** 即可（每次发布都会在 Release 说明中附带官方 SHA-256 校验码）。

### 核心功能

- **熟悉的 AE 快捷键**：鼠标放在 PotatoKey 时间线上，按 `P / S / R / T` 分别查看位置、缩放、旋转、不透明度（加 `Shift` 叠加显示），`U` 看全部动画属性，`UU` 看改过的属性，`EE` 看表达式，`Alt + Shift + P/S/R/T` 直接打关键帧。
- **修剪、分割与批量错帧**：拖动图层两端修剪出入点，`[` / `]` 移动入出点，`Alt + [` / `]` 修剪到播放头，`Ctrl + Shift + D` 从播放头分割；右键支持一键批量错帧。
- **F9 缓动与独立复制曲线**：`F9` 缓动、`Shift + F9` 缓入、`Ctrl + Shift + F9` 缓出；`Ctrl + Alt + C / V` 只复制粘贴缓动曲线，不改动原数值；`Alt` 拖首尾帧等比例缩放关键帧间距。
- **速度曲线 & 数值曲线**：按 `3` 切速度曲线、`2` 切数值曲线、`1` 回时间轴，`F` 适配选中内容。「智能适配」会把选中的曲线自动缩放到合适的高度。
- **直接 K 不透明度**：选中模型或文字按 `T` 即可直接打不透明度关键帧，不用手动进着色器连节点。
- **表达式**：按住 `Alt` 点击秒表打开表达式，支持 `wiggle`、`loopOut` 等常用表达式，并支持螺旋图标拖线关联属性。
- **三维运动路径 & 27 点换锚点**：支持开启空间路径在 3D 视图直接拖弯轨迹、沿路径朝向；按 `Y` 弹出 27 点快速切换三维锚点（不跳位，按住 `Ctrl` 吸附顶点）。
- **文字动画**：文字图层可以像 AE 那样逐字做位置、缩放、旋转、字距、填色等动画，自带预设，支持路径文字。
- **侧栏和搜索条**：`Shift + N` 打开侧栏，放着曲线库、对齐、错帧和空对象；`Shift + Space` 打开搜索条，可以加效果、拍快照。
- **运动模糊**：时间线表头点一下就能开关，右键选快门角度和快门位置；用 Cycles 渲染时还能逐层开关。
- **拖线绑父级 & 模型遮罩**：直接从「父级」「遮罩」列拖螺旋图标到目标模型，支持交集/差集裁剪。

> 配合 **[PotatoDrop](https://github.com/potatomotion/PotatoDrop)** 一起用：AE 里做好的动画一键传进 Blender 后，可直接在 PotatoKey 里继续调曲线和节奏。

### 源码

| 文件夹 | 内容 |
| --- | --- |
| `potato_motion/` | Blender 插件本体（Python） |
| `potatokey-setup/` | Windows 安装程序（C#）和打包脚本 |

**直接从源码用**：把 `potato_motion` 文件夹压成 zip，在 Blender 的「偏好设置 → 插件 → 从磁盘安装」里选它。

**自己打包安装程序**（Windows，需要 Python 3）：

```powershell
python potatokey-setup\package.py
```

生成的文件在 `dist`。仓库里不包含更新签名的私钥。改版自己发布的话，请换掉 `potato_motion/distribution.py` 里的更新地址和公钥。

### 开源协议

[GPL-3.0-or-later](LICENSE)：可以免费使用、修改和分发，商用也行；分发改过的版本时，要用同样的协议公开源码。用到的第三方内容见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 反馈 Bug / 提需求

遇到报错、快捷键冲突或有功能想法，欢迎直接提 **[Issue](https://github.com/potatomotion/PotatoKey/issues/new/choose)**。

- 个人网站 & 作品集：[potatomotion.cn](https://potatomotion.cn)
- Bilibili：[B 站主页](https://b23.tv/dhJKOyw)
- 邮箱：`hi@potatomotion.cn`

---

## English

**PotatoKey** brings an After Effects-style timeline, shortcuts, speed graph, and motion workflow directly into **Blender** — completely free to use.

> **Open source**: the full source code lives in this repository under [GPL-3.0-or-later](LICENSE). If you just want to use the plugin, grab the installer.

### Download & Quick Start

- **Official Website**: [potatomotion.cn/plugins](https://potatomotion.cn/plugins)
- **GitHub Releases**: [Download Latest Installer](https://github.com/potatomotion/PotatoKey/releases/latest)
- **Blender 5.3 or newer** · [macOS (Apple Silicon)](potatokey-setup/macos/README.md) · Windows

**Windows**

1. Save your work and close Blender.
2. Run the installer and click **Install**.
3. Open Blender, switch any editor to **Timeline**, and click **PotatoKey** in the top bar (click again to close).
4. Right-click the **PotatoKey** button to switch between English / Chinese or check for updates.

> **Windows SmartScreen warning**: Because this is a free indie tool without a paid code-signing certificate, Windows may show an "Unknown publisher" prompt. Click **More info → Run anyway** and check the SHA-256 hash in the Release notes.

### Highlights

- **Familiar AE Shortcuts**: `P / S / R / T` (with `Shift` to stack), `U` / `UU` / `EE`, and `Alt + Shift + P/S/R/T` to keyframe immediately.
- **Trim, Split & Stagger**: Drag layer edges, `[` / `]`, `Alt + [` / `]`, `Ctrl + Shift + D` to split at playhead, and batch stagger keyframes/layers from the context menu.
- **F9 Easing & Curve Copy/Paste**: `F9` / `Shift+F9` / `Ctrl+Shift+F9`, copy/paste easing curves only via `Ctrl+Alt+C / V`, and `Alt`-drag to stretch keyframe ranges.
- **Speed & Value Graphs**: Press `3` for Speed Graph, `2` for Value Graph, `1` for Timeline, `F` to frame selection. Auto Fit scales the selected curves to a comfortable height.
- **Direct Opacity Keyframing**: Select any object/text, press `T`, and keyframe opacity without wiring shader nodes by hand.
- **Expressions**: `Alt`-click the stopwatch for common expressions like `wiggle()` and `loopOut()`, or pick-whip properties together.
- **3D Motion Paths & 27-Point Anchor**: Bend spatial paths in the 3D Viewport with auto-orient, and press `Y` to move the 3D anchor without shifting object position.
- **Text Animation**: Animate text layers letter by letter, as in After Effects: position, scale, rotation, tracking, fill and more, with presets and text on a path.
- **Sidebar & Quick Search**: `Shift + N` opens curves, align, stagger and nulls. `Shift + Space` adds effects and takes snapshots.
- **Motion Blur**: Toggle it from the timeline header and right-click for shutter angle and position. With Cycles, you can also switch it per layer.
- **Pick-Whip Parenting & 3D Mattes**: Drag pick-whips to parent layers or clip objects with intersection/difference mattes.

Works great alongside **[PotatoDrop](https://github.com/potatomotion/PotatoDrop)** (Illustrator / After Effects / Blender bridge).

### Source Code

| Folder | What's inside |
| --- | --- |
| `potato_motion/` | The Blender add-on (Python) |
| `potatokey-setup/` | Windows installer (C#) and packaging script |

**Run from source**: zip the `potato_motion` folder and pick it in Blender under **Preferences → Add-ons → Install from Disk**.

**Build the installer** (Windows, needs Python 3):

```powershell
python potatokey-setup\package.py
```

The files land in `dist`. The private update-signing key is not in this repository. If you publish your own version, replace the update URL and public key in `potato_motion/distribution.py`.

### License

[GPL-3.0-or-later](LICENSE): free to use, modify and share, commercial use included. If you distribute a modified version, share its source under the same license. Third-party parts are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Feedback & Contact

Found a bug or have an idea? Open an **[Issue](https://github.com/potatomotion/PotatoKey/issues/new/choose)**!

- Website: [potatomotion.cn](https://potatomotion.cn)
- Email: `hi@potatomotion.cn`
