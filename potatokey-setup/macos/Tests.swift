// SPDX-License-Identifier: GPL-3.0-or-later
import Foundation

@main
struct Tests {
    enum Failure: Error { case failed(String) }

    static func check(_ name: String, _ condition: @autoclosure () throws -> Bool) throws {
        guard try condition() else { throw Failure.failed(name) }
        print("PASS", name)
    }

    static func reject(_ name: String, _ reason: SetupError, _ body: () throws -> Installer.Result) throws {
        do { _ = try body() }
        catch let error as SetupError where error == reason { print("PASS", name); return }
        throw Failure.failed(name)
    }

    static func main() {
        do { try run() }
        catch { fputs("FAIL \(error)\n", stderr); exit(1) }
    }

    static func run() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("土豆 安装 \(UUID().uuidString)")
        try fm.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: root) }
        let home = root.appendingPathComponent("用户 Home")
        let payload = root.appendingPathComponent("安装文件 Payload")
        try fm.copyItem(at: URL(fileURLWithPath: CommandLine.arguments[1]), to: payload)
        let installer = Installer(home: home, payload: payload)
        let profiles = home.appendingPathComponent("Library/Application Support/Blender")
        let version = Release.minimum
        let profile = profiles.appendingPathComponent(version)
        let addons = profile.appendingPathComponent("scripts/addons")
        let dest = addons.appendingPathComponent("potato_motion")
        let prefs = profile.appendingPathComponent("config/userpref.blend")
        let original = Data("user preferences".utf8)
        try fm.createDirectory(at: prefs.deletingLastPathComponent(), withIntermediateDirectories: true)
        try original.write(to: prefs)
        for v in ["5.2", "5.3.1", "5.30x", "5.10", "6.0"] {
            try fm.createDirectory(at: profiles.appendingPathComponent(v), withIntermediateDirectories: true)
        }
        let apps = root.appendingPathComponent("Applications")
        let app = apps.appendingPathComponent("Blender 新.app/Contents")
        let exe = app.appendingPathComponent("MacOS/Blender")
        try fm.createDirectory(at: exe.deletingLastPathComponent(), withIntermediateDirectories: true)
        try fm.createDirectory(at: app.appendingPathComponent("Resources/6.1"), withIntermediateDirectories: true)
        try Data().write(to: exe)
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exe.path)
        try check("profiles, app discovery and numeric ordering",
                  installer.versions(applications: [apps]) == ["6.1", "6.0", "5.10", version])
        for v in ["5.2", "05.3", "5.03", "../6.0", "5.3/../x", "5.3\n"] {
            try reject("invalid target \(v.debugDescription)", .unsupported) { try installer.install(v, blenderRunning: false) }
        }
        func install() throws -> Installer.Result { try installer.install(version, blenderRunning: false) }
        try reject("running Blender", .running) { try installer.install(version, blenderRunning: true) }
        try check("no write on refusal", !fm.fileExists(atPath: addons.path))
        try check("first install in Chinese path with spaces", try install() == .installed)
        let initFile = dest.appendingPathComponent("__init__.py")
        let inode = try fm.attributesOfItem(atPath: initFile.path)[.systemFileNumber] as? NSNumber
        try fm.createDirectory(at: dest.appendingPathComponent("__pycache__"), withIntermediateDirectories: false)
        try check("repeat with bytecode cache", try install() == .unchanged)
        try check("same file retained", try fm.attributesOfItem(atPath: initFile.path)[.systemFileNumber] as? NSNumber == inode)
        let pristine = try Data(contentsOf: initFile)
        for change in ["# local changes", #"bl_info={"version":(99,0,0)}"#, #"bl_info={"version":(1,0,0)}"#] {
            let edited = Data(change.utf8)
            try edited.write(to: initFile)
            try reject("conflict", .conflict, install)
            try check("kept \(change)", try Data(contentsOf: initFile) == edited)
        }
        try pristine.write(to: initFile)
        let extra = dest.appendingPathComponent("custom.py")
        try original.write(to: extra)
        try reject("extra local module", .conflict, install)
        try check("extra file retained", try Data(contentsOf: extra) == original)
        try fm.removeItem(at: extra)
        try fm.removeItem(at: initFile)
        try fm.createSymbolicLink(at: initFile, withDestinationURL: payload.appendingPathComponent("__init__.py"))
        try reject("linked module", .conflict, install)
        try fm.moveItem(at: dest, to: root.appendingPathComponent("备份"))
        try fm.createSymbolicLink(at: dest, withDestinationURL: root.appendingPathComponent("missing"))
        try reject("dangling destination", .conflict, install)
        try fm.removeItem(at: dest)
        let single = addons.appendingPathComponent("potato_motion.py")
        try original.write(to: single)
        try reject("single-file collision", .conflict, install)
        try fm.removeItem(at: single)
        try fm.removeItem(at: addons)
        let outside = root.appendingPathComponent("other")
        try fm.createDirectory(at: outside, withIntermediateDirectories: false)
        try fm.createSymbolicLink(at: addons, withDestinationURL: outside)
        try reject("linked parent", .unsafePath, install)
        try check("link target untouched", try fm.contentsOfDirectory(atPath: outside.path).isEmpty)
        try fm.removeItem(at: addons)
        try fm.createDirectory(at: addons, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o500])
        if getuid() != 0 {
            do { _ = try install(); throw Failure.failed("read-only directory") }
            catch let error as CocoaError where error.code == .fileWriteNoPermission { print("PASS write denied") }
        }
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: addons.path)
        try original.write(to: payload.appendingPathComponent("updates.py"))
        try reject("damaged payload", .damaged, install)
        try check("no partial installation", try fm.contentsOfDirectory(atPath: addons.path).isEmpty)
        try check("preferences untouched", try Data(contentsOf: prefs) == original)
    }
}
