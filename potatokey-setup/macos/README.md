# PotatoKey 在 macOS 上的安装与构建

适用于 Apple Silicon、macOS 13 或更高版本和 Blender 5.3 或更高版本。当前版本在 Apple Silicon 的 Blender 5.3.1 后台验证过安装、启停和曲线操作。图形界面和 Metal 绘制仍待实机交互验证。

## 双击安装

1. 保存工程并退出 Blender。解压 `PotatoKey-Setup-<版本>-macOS-arm64.zip`，双击 `PotatoKey Setup.app`。
2. 选中 Blender 版本，点击「安装」。安装器从本机应用目录和当前用户的配置目录识别版本。若找不到，请先启动一次 Blender 并退出。
3. 打开 Blender，在「偏好设置 → 插件」中搜索并勾选 PotatoKey。切到「时间线」，点击顶栏的 PotatoKey。

安装器离线运行，无需管理员权限。只安装到当前用户的以下目录，不会自动启用插件、启动 Blender 或写入偏好。

```text
~/Library/Application Support/Blender/<主版本.次版本>/scripts/addons/potato_motion
```

安装器先校验内置文件，在同一目录下暂存并复核，最后以独占方式就位。相同文件重复安装时原样保留。不同版本、修改过的副本、同名文件或目录链接会阻止覆盖。升级前请退出 Blender，备份并核对旧目录，把它移到插件搜索路径以外后再安装。卸载时先在 Blender 中停用，退出后只移走上面的插件目录。Windows 专用的自动更新在 Mac 上不可用。

当前安装器只做本地临时签名，未经 Apple 开发者签名或公证。如果 macOS 阻止打开，请使用下面的手装方式。无需更改系统安全设置。

## 手动安装

使用自定义配置目录或便携版时，请直接使用手装包。先备份同名插件和本地改动。Blender 的手装流程由 Blender 自行管理，可能覆盖旧文件。

在 Blender「偏好设置 → 插件」中打开右上角菜单，选择「从磁盘安装」，选取未解压的 `PotatoKey-<版本>.zip`。这个 ZIP 的顶层目录是 `potato_motion/`。完成后检查插件已勾选。安装器压缩包和源码包都不能用作手装包。

## 离线构建和测试

在安装了 Python 3.9 或更高版本、Apple 命令行开发工具和 macOS SDK 的 Apple Silicon Mac 上，从仓库根目录或解压后的 Mac 源码目录运行。无需下载第三方依赖，也无需证书。

```sh
python3 -IB potatokey-setup/macos/build.py --test
(cd dist/macOS && shasum -a 256 -c SHA256SUMS)
```

构建脚本在临时目录复用 `package.py --zip-only`，版本与 Blender 下限取自插件的 `bl_info`。Swift 编译目标为 `arm64-apple-macosx13.0`。输出在 `dist/macOS/`，包括安装器、手装 ZIP、配套源码和校验清单。以该目录的校验清单为准。压缩时固定条目顺序、权限和时间。不同工具链的二进制文件可能有差异。

`--test` 在独立临时目录模拟用户配置，覆盖中文和空格路径、版本筛选、重复安装、冲突、链接、只读目录和损坏文件。无参数构建仍会验证本地签名并运行安装器的 `--check` 自检。解压后也可以手动检查，不会打开窗口或安装插件。

```sh
"./PotatoKey Setup.app/Contents/MacOS/PotatoKeySetup" --check
```

如有 Blender，可另行测试手装包。将下面的路径和版本换成本机的实际值。测试使用全新的临时用户配置、出厂设置、后台和离线模式，不打开工程、不保存偏好、不渲染。

```sh
python3 -IB potatokey-setup/macos/test_blender.py \
  "/Applications/Blender.app/Contents/MacOS/Blender" \
  dist/macOS/PotatoKey-2.5.75.zip
```

## 许可

PotatoKey © 2026 Potato，采用 GPL-3.0-or-later。安装器与配套源码都包含 `LICENSE` 和 `THIRD_PARTY_NOTICES.md`。分发时请同时提供许可、第三方声明和对应版本的源码。
