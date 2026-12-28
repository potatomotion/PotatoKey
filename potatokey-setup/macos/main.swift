// SPDX-License-Identifier: GPL-3.0-or-later
import AppKit

let setup = Installer(home: FileManager.default.homeDirectoryForCurrentUser,
                      payload: Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/potato_motion"))

// Non-interactive smoke check for the actual app bundle. No NSApplication or user profile access.
if CommandLine.arguments.dropFirst().contains("--check") {
    do {
        try setup.checkPayload()
        print("PotatoKey \(Release.version) · Blender \(Release.minimum)+ · \(Release.files.count) files OK")
        exit(0)
    } catch {
        fputs(error.localizedDescription + "\n", stderr)
        exit(1)
    }
}

func message(_ title: String, _ detail: String, warning: Bool = false) {
    let alert = NSAlert()
    alert.alertStyle = warning ? .warning : .informational
    alert.messageText = title
    alert.informativeText = detail
    alert.addButton(withTitle: tr("好", "OK"))
    alert.runModal()
}

func runInstaller() throws {
    try setup.checkPayload()
    let versions = setup.versions(applications: [
        URL(fileURLWithPath: "/Applications"),
        setup.home.appendingPathComponent("Applications")
    ])
    guard !versions.isEmpty else {
        message(tr("未找到 Blender \(Release.minimum) 或更高版本", "Blender \(Release.minimum) or newer not found"),
                tr("请先启动一次 Blender 并退出，再运行安装器。自定义配置目录请在 Blender 中从磁盘安装插件 ZIP。",
                   "Open Blender once, quit and retry. For custom profiles, use Install from Disk with the add-on ZIP."))
        return
    }
    let alert = NSAlert()
    alert.messageText = tr("安装 PotatoKey \(Release.version)", "Install PotatoKey \(Release.version)")
    alert.informativeText = tr("请先退出 Blender。仅为当前用户安装，保留已有版本和偏好。安装后需在 Blender 中启用插件。",
                               "Quit Blender first. Only your account is affected. Existing copies and preferences are preserved. Enable the add-on in Blender after installation.")
    let panel = NSView(frame: NSRect(x: 0, y: 0, width: 350, height: 82))
    let menu = NSPopUpButton(frame: NSRect(x: 0, y: 52, width: 350, height: 28))
    menu.addItems(withTitles: versions.map { "Blender " + $0 })
    panel.addSubview(menu)
    let path = NSTextField(wrappingLabelWithString:
        "~/Library/Application Support/Blender/\n" + tr("〈所选版本〉", "<version>") + "/scripts/addons/potato_motion")
    path.frame = NSRect(x: 4, y: 0, width: 344, height: 44)
    path.font = .systemFont(ofSize: 12)
    path.textColor = .secondaryLabelColor
    panel.addSubview(path)
    alert.accessoryView = panel
    alert.addButton(withTitle: tr("安装", "Install"))
    alert.addButton(withTitle: tr("取消", "Cancel")).keyEquivalent = "\u{1b}"
    guard alert.runModal() == .alertFirstButtonReturn, versions.indices.contains(menu.indexOfSelectedItem) else { return }

    let version = versions[menu.indexOfSelectedItem]
    let running = NSWorkspace.shared.runningApplications.contains {
        $0.bundleIdentifier == "org.blenderfoundation.blender" || $0.executableURL?.lastPathComponent.lowercased() == "blender"
    }
    let result = try setup.install(version, blenderRunning: running)
    let title = result == .installed ? tr("已安装至 Blender ", "Installed for Blender ") + version
                                    : tr("已安装相同版本，文件未改动", "Already installed. No files changed.")
    message(title, tr("打开 Blender → 偏好设置 → 插件，搜索并勾选 PotatoKey。然后在时间线顶栏点击 PotatoKey。",
                      "In Blender → Preferences → Add-ons, search for and enable PotatoKey. Click PotatoKey in the Timeline header."))
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
app.finishLaunching()
app.activate(ignoringOtherApps: true)
do {
    try runInstaller()
} catch {
    message(tr("未安装 PotatoKey", "PotatoKey was not installed"), error.localizedDescription, warning: true)
}
