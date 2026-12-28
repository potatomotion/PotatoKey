// SPDX-License-Identifier: GPL-3.0-or-later
import CryptoKit
import Darwin
import Foundation

func tr(_ zh: String, _ en: String) -> String {
    Locale.preferredLanguages.first?.hasPrefix("zh") == true ? zh : en
}

enum SetupError: LocalizedError {
    case unsafePath, conflict, damaged, unsupported, running
    var errorDescription: String? {
        switch self {
        case .unsafePath:
            return tr("安装路径含链接或非目录，已停止。", "A link or non-directory blocks the install path.")
        case .conflict:
            return tr("已存在不同版本或改动。已保留原件，请先备份并手动核对。",
                      "An existing copy differs. Back up and review it manually. Nothing was replaced.")
        case .damaged:
            return tr("安装文件校验失败，请重新获取完整安装包。", "Integrity check failed. Download the complete installer again.")
        case .unsupported:
            return tr("请选择受支持的 Blender 版本。", "Choose a supported Blender version.")
        case .running:
            return tr("请先保存工程并退出 Blender。", "Save your work and quit Blender first.")
        }
    }
}

struct Installer {
    let home: URL
    let payload: URL
    private let fm = FileManager.default
    private let components = ["Library", "Application Support", "Blender"]
    private let module = "potato_motion"

    private var profiles: URL { components.reduce(home) { $0.appendingPathComponent($1) } }

    static func supported(_ name: String) -> Bool {
        guard name.range(of: #"^[1-9][0-9]?\.(0|[1-9][0-9]?)\z"#, options: .regularExpression) != nil else { return false }
        return name.compare(Release.minimum, options: .numeric) != .orderedAscending
    }

    func versions(applications: [URL]) -> [String] {
        var found = Set<String>()
        func collect(_ base: URL) {
            for v in (try? fm.contentsOfDirectory(atPath: base.path)) ?? [] where Self.supported(v) {
                if (try? kind(base.appendingPathComponent(v))) == S_IFDIR { found.insert(v) }
            }
        }
        collect(profiles)
        for root in applications {
            for name in (try? fm.contentsOfDirectory(atPath: root.path)) ?? []
                where name.lowercased().hasPrefix("blender") && name.hasSuffix(".app") {
                let app = root.appendingPathComponent(name)
                if fm.isExecutableFile(atPath: app.appendingPathComponent("Contents/MacOS/Blender").path) {
                    collect(app.appendingPathComponent("Contents/Resources"))
                }
            }
        }
        return found.sorted { $0.compare($1, options: .numeric) == .orderedDescending }
    }

    // lstat distinguishes a dangling link from a genuinely unused destination.
    private func kind(_ url: URL) throws -> mode_t? {
        var info = stat()
        if lstat(url.path, &info) == 0 { return info.st_mode & S_IFMT }
        if errno == ENOENT { return nil }
        throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }

    private func matches(_ folder: URL, installed: Bool = false) throws -> Bool {
        guard try kind(folder) == S_IFDIR else { return false }
        var names = Set(try fm.contentsOfDirectory(atPath: folder.path))
        if installed, try kind(folder.appendingPathComponent("__pycache__")) == S_IFDIR {
            names.remove("__pycache__")
        }
        guard names == Set(Release.files.keys) else { return false }
        for (name, digest) in Release.files {
            let file = folder.appendingPathComponent(name)
            guard try kind(file) == S_IFREG else { return false }
            let data = try Data(contentsOf: file)
            if SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() != digest { return false }
        }
        return true
    }

    func checkPayload() throws {
        guard try matches(payload) else { throw SetupError.damaged }
    }

    enum Result { case installed, unchanged }

    func install(_ version: String, blenderRunning: Bool) throws -> Result {
        guard !blenderRunning else { throw SetupError.running }
        guard Self.supported(version) else { throw SetupError.unsupported }
        try checkPayload()
        var base = home
        for part in components + [version, "scripts", "addons"] {
            base.appendPathComponent(part)
            if try kind(base) == nil {
                try fm.createDirectory(at: base, withIntermediateDirectories: false)
            }
            guard try kind(base) == S_IFDIR else { throw SetupError.unsafePath }
        }
        let destination = base.appendingPathComponent(module)
        for ext in ["py", "zip"] {
            if try kind(destination.appendingPathExtension(ext)) != nil { throw SetupError.conflict }
        }
        if try kind(destination) != nil {
            guard try matches(destination, installed: true) else { throw SetupError.conflict }
            return .unchanged
        }
        // Publish the complete, verified directory in one step. An intervening
        // install (even an empty directory) must never be replaced.
        let stage = base.appendingPathComponent(".potatokey-\(UUID().uuidString)")
        try fm.createDirectory(at: stage, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? fm.removeItem(at: stage) }
        for name in Release.files.keys {
            try fm.copyItem(at: payload.appendingPathComponent(name), to: stage.appendingPathComponent(name))
        }
        guard try matches(stage) else { throw SetupError.damaged }
        if renamex_np(stage.path, destination.path, UInt32(RENAME_EXCL)) != 0 {
            if errno == EEXIST { throw SetupError.conflict }
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        return .installed
    }
}
