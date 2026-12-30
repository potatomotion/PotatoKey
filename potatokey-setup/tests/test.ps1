# 安装程序测试。全部在临时沙盒里跑：假的 APPDATA / LOCALAPPDATA、单独的注册表位置，不碰本机已装的插件。
# test.ps1 -Case 安装更新卸载|回退|界面 [-Shots 目录]    多个 -Case 可以开几个进程一起跑
param([string[]]$Case = @('安装更新卸载', '回退', '界面'), [string]$Shots)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$here = Split-Path $PSScriptRoot -Parent
$out = (Get-ChildItem -LiteralPath (Split-Path (Split-Path $here -Parent) -Parent) -Directory | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'PotatoDrop.zip') } | Select-Object -First 1).FullName
$exe = Join-Path $out '安装程序\PotatoKey-Setup.exe'
$harness = Join-Path $out '安装程序\测试\PotatoKey-Harness.exe'
$blender = 'C:\steam\steamapps\common\Blender\blender.exe'
$version = [Diagnostics.FileVersionInfo]::GetVersionInfo($exe).FileVersion -replace '\.0$'

function Assert($ok, $what) { if (!$ok) { throw "没通过：$what" }; "  对 $what" }
function New-Box($name) {
    $b = Join-Path ([IO.Path]::GetTempPath()) ('pkset-' + $name + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
    foreach ($d in 'Roaming', 'Local', 'Roaming\Blender Foundation\Blender\5.3\config') { [void](New-Item -ItemType Directory -Force (Join-Path $b $d)) }
    $env:POTATOKEY_TEST = $b; $env:APPDATA = "$b\Roaming"; $env:LOCALAPPDATA = "$b\Local"
    $script:box = $b; $script:root = "$b\Roaming\Blender Foundation\Blender\5.3"; $script:addon = "$root\scripts\addons\potato_motion"
    $script:key = "HKCU:\Software\PotatoKeyTest\$(Split-Path $b -Leaf)\Microsoft\Windows\CurrentVersion\Uninstall\PotatoKey"
}
function Remove-Box { Remove-Item -LiteralPath $box -Recurse -Force; Remove-Item "HKCU:\Software\PotatoKeyTest\$(Split-Path $box -Leaf)" -Recurse -Force -ErrorAction SilentlyContinue }
function Invoke-Setup { (Start-Process $exe -ArgumentList (@('/silent') + $args) -Wait -PassThru -WindowStyle Hidden).ExitCode }
# 在沙盒设置里跑一小段 Blender 脚本，返回以 >> 开头的输出
function Invoke-Blender($code) {
    $f = Join-Path $box 'probe.py'; [IO.File]::WriteAllText($f, $code)
    $env:BLENDER_USER_RESOURCES = $root
    try { @(& $blender --background --python-exit-code 1 --python $f | Where-Object { $_ -like '>>*' }) } finally { $env:BLENDER_USER_RESOURCES = $null }
}
function Set-OldVersion($v) {
    # 旧版：拿现在的包改版本号，加一个新版没有的文件
    [void](New-Item -ItemType Directory -Force $addon)
    Copy-Item (Join-Path $here '..\potato_motion\*.py') $addon
    $i = "$addon\__init__.py"
    $source = [IO.File]::ReadAllText($i)
    $versionField = [regex]'(?<="version":)\(\d+,\d+,\d+\)'
    if (!$versionField.IsMatch($source)) { throw '测试插件的 bl_info 中找不到版本号' }
    [IO.File]::WriteAllText($i, $versionField.Replace($source, $v, 1))
    [IO.File]::WriteAllText("$addon\old_only.py", '# old')
}

foreach ($c in $Case) {
    "== $c"
    New-Box ($c -replace '[^a-z]', 'x')
    if ($c -eq '安装更新卸载') {
        # 先放一份用户自己的设置：开着某个开关、另有一个插件
        $null = Invoke-Blender "import bpy;p=bpy.context.preferences;p.view.show_tooltips_python=True;p.filepaths.use_scripts_auto_execute=True;bpy.ops.wm.save_userpref()"
        Assert ((Invoke-Setup) -eq 0) '全新安装返回 0'
        Assert ((Get-ChildItem $addon -Filter *.py).Count -eq (Get-ChildItem (Join-Path $here '..\potato_motion') -Filter *.py).Count) '文件齐'
        $q = "import bpy,sys;p=bpy.context.preferences;m=sys.modules.get('potato_motion');print('>>',m and '.'.join(map(str,m.bl_info['version'])),p.view.show_tooltips_python,p.filepaths.use_scripts_auto_execute,'potato_motion' in p.addons)"
        Assert ((Invoke-Blender $q) -eq ">> $version True True True") 'Blender 打开就已启用，用户原来的设置没变'
        Assert ((Get-ItemProperty $key).UninstallString -like '*PotatoKey-Setup.exe" /uninstall') '系统的卸载列表里有'
        Remove-Item $addon -Recurse -Force; Set-OldVersion '(2,5,40)'
        Assert ((Invoke-Setup) -eq 0) '从旧版更新返回 0'
        Assert (!(Test-Path "$addon\old_only.py")) '旧版多余的文件已清掉'
        Assert ((Invoke-Blender $q) -eq ">> $version True True True") '更新后版本正确'
        1..4 | ForEach-Object { $null = Invoke-Setup }
        Assert ((Get-ChildItem "$root\scripts\.potatokey-backups").Count -le 3) '旧备份最多留 3 份'
        Assert ((Invoke-Setup '/uninstall') -eq 0) '卸载返回 0'
        Assert (!(Test-Path $addon) -and !(Test-Path "$root\scripts\.potatokey-backups") -and !(Test-Path $key)) '插件、备份、登记都清掉了'
        Assert ((Invoke-Blender $q) -eq '>> None True True False') '卸载后设置里不再引用插件，用户设置还在'
        Assert (!(Test-Path "$box\Local\PotatoKey")) '保留的安装程序也删了'
    }
    if ($c -eq '回退') {
        [IO.File]::WriteAllText("$box\running", '')
        Assert ((Invoke-Setup) -eq 2) 'Blender 开着时不动文件'
        Assert (!(Test-Path $addon)) '确实没动'
        Remove-Item "$box\running"
        Set-OldVersion '(9,0,0)'
        Assert ((Invoke-Setup) -eq 1) '不会用旧包盖掉更新的版本'
        Assert (Test-Path "$addon\old_only.py") '更新的版本原样保留'
        [IO.File]::WriteAllText("$addon\__init__.py", 'print("someone else")')
        Assert ((Invoke-Setup) -eq 1) '同名但不是 PotatoKey 的文件夹不碰'
        Assert ([IO.File]::ReadAllText("$addon\__init__.py") -eq 'print("someone else")') '内容没变'
        Remove-Item $addon -Recurse -Force; Set-OldVersion '(2,5,40)'
        $lock = [IO.File]::Open("$addon\language.py", 'Open', 'Read', 'None')
        try { Assert ((Invoke-Setup) -eq 1) '文件被占用时报失败' } finally { $lock.Close() }
        Assert ((Test-Path "$addon\old_only.py") -and [IO.File]::ReadAllText("$addon\__init__.py").Contains('(2,5,40)')) '占用时旧版完整保留'
        # 坏掉的设置文件：安装照做，设置原样还回去
        [IO.File]::WriteAllText("$root\config\userpref.blend", 'broken')
        $code = Invoke-Setup
        Assert ($code -in 0, 4) '设置文件坏了也能装'
        Assert (Test-Path "$addon\updates.py") '新文件已就位'
    }
    if ($c -eq '界面') {
        if (!$Shots) { $Shots = Join-Path $box 'shots' }
        [void](New-Item -ItemType Directory -Force $Shots)
        $run = "$box\running"
        & $harness $Shots "图:01首页,点:选择版本,图:02选择,点:Blender 5.3,点:好,图:03没选,点:选择版本,点:Blender 5.3,点:好,开:$run,点:安装,图:04等待,关:$run,到:正在安装,等:700,图:05安装a,等:600,图:06安装b,等:600,图:07安装c,到:安装完成,等:40,图:08变身a,等:180,图:09变身b,等:200,图:10变身c,等:2200,图:11完成"
        Assert ($LASTEXITCODE -eq 0) '安装走完整个界面'
        & $harness $Shots "图:12重装,点:卸载,图:13卸载,点:取消"
        Assert ($LASTEXITCODE -eq 0) '装好后再打开'
        & $harness $Shots "点:卸载,到:已卸载,图:14卸完" x
        Assert ($LASTEXITCODE -eq 0) '卸载走完整个界面'
        [void](New-Item -ItemType Directory -Force $addon); [IO.File]::WriteAllText("$addon\__init__.py", 'x=1')
        & $harness $Shots "点:安装,到:没有装好,图:15失败"
        Assert ($LASTEXITCODE -eq 0) '失败页'
    }
    Remove-Box
}
'全部通过'
