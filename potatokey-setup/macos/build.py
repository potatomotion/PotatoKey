# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Apple Silicon app and the manual add-on ZIP entirely offline."""
import ast
import hashlib
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "dist" / "macOS"
INFO = ast.literal_eval(ast.parse((ROOT / "potato_motion/__init__.py").read_bytes()).body[0].value)
VERSION = ".".join(map(str, INFO["version"]))
MINIMUM = ".".join(map(str, INFO["blender"][:2]))
NAME = f"PotatoKey-{VERSION}"
APP = "PotatoKey Setup.app"


def run(*args):
    subprocess.run(args, check=True, cwd=ROOT)


def archive(output, entries):
    # Stable order, timestamps and permissions, including the executable bit on macOS.
    with zipfile.ZipFile(output, "w") as z:
        for name, data, mode in sorted(entries):
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100000 | mode) << 16
            z.writestr(info, data, zipfile.ZIP_DEFLATED, compresslevel=9)


def icon(work, resources):
    # The upstream ICO already contains PNG images at these resolutions.
    src = (HERE.parent / "art/key.ico").read_bytes()
    icons = work / "Setup.iconset"
    icons.mkdir()
    for i in range(struct.unpack_from("<H", src, 4)[0]):
        size, length, offset = struct.unpack_from("<B7xII", src, 6 + 16*i)
        size = size or 256
        if size in (16, 32, 128, 256):
            (icons / f"icon_{size}x{size}.png").write_bytes(src[offset:offset + length])
    run("/usr/bin/iconutil", "-c", "icns", icons, "-o", resources / "Setup.icns")


def payload(work, folder):
    # Reuse the upstream ZIP-only path. runpy also handles long UTF-8 lines on Apple's Python 3.9.
    # Keep the Windows builder's auxiliary output and timestamped ZIP outside the release.
    source = work / "source"
    addon = source / "potato_motion"
    addon.mkdir(parents=True)
    for p in (ROOT / "potato_motion").glob("*.py"):
        if p.is_symlink() or not p.is_file():
            raise ValueError(p.name)
        shutil.copyfile(p, addon / p.name)
    for p in [ROOT / "LICENSE", ROOT / "THIRD_PARTY_NOTICES.md",
              HERE.parent / "package.py", HERE.parent / "art/key.ico",
              *(HERE / n for n in ("Installer.swift", "main.swift", "Tests.swift",
                                   "build.py", "test_blender.py", "README.md"))]:
        dst = source / p.relative_to(ROOT)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dst)
    run(sys.executable, "-IB", "-c", "import runpy,sys; sys.argv.pop(0); "
        "runpy.run_path(sys.argv[0], run_name='__main__')", source / "potatokey-setup/package.py", "--zip-only")
    with zipfile.ZipFile(source / "dist" / (NAME + ".zip")) as z:
        files = {}
        for entry in z.infolist():
            name = Path(entry.filename).name
            if (not re.fullmatch(r"potato_motion/[A-Za-z_][A-Za-z0-9_]*\.py", entry.filename)
                    or name.lower() in files):
                raise ValueError(entry.filename)
            data = z.read(entry)
            if data != (ROOT / entry.filename).read_bytes():
                raise ValueError(name)
            (folder / name).write_bytes(data)
            files[name.lower()] = (name, hashlib.sha256(data).hexdigest())
    if not {"__init__.py", "updates.py", "distribution.py"} <= files.keys():
        raise ValueError("Incomplete payload")
    manifest = ",\n".join(f'        "{n}": "{digest}"' for n, digest in files.values())
    (work / "Release.swift").write_text(
        'enum Release {\n'
        f'    static let version = "{VERSION}"\n    static let minimum = "{MINIMUM}"\n'
        '    static let files = [\n' + manifest + '\n    ]\n}\n', encoding="utf-8")
    archive(work / (NAME + ".zip"), [("potato_motion/" + p.name, p.read_bytes(), 0o644)
                                     for p in folder.iterdir()])


def build(work):
    app = work / APP
    contents = app / "Contents"
    resources = contents / "Resources"
    folder = resources / "potato_motion"
    exe = contents / "MacOS" / "PotatoKeySetup"
    folder.mkdir(parents=True)
    exe.parent.mkdir()
    payload(work, folder)
    icon(work, resources)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        (resources / name).write_bytes((ROOT / name).read_bytes())
    (contents / "Info.plist").write_bytes(plistlib.dumps(dict(
        CFBundleName="PotatoKey Setup", CFBundleExecutable=exe.name, CFBundlePackageType="APPL",
        CFBundleIdentifier="org.potatomotion.potatokey.setup", CFBundleShortVersionString=VERSION,
        CFBundleVersion=VERSION, CFBundleIconFile="Setup.icns", LSMinimumSystemVersion="13.0",
        CFBundleLocalizations=["zh-Hans", "en"], NSHighResolutionCapable=True,
        NSHumanReadableCopyright="PotatoKey · Copyright © 2026 Potato · GPL-3.0-or-later")))
    swift = ["xcrun", "swiftc", "-target", "arm64-apple-macosx13.0", "-O", "-warnings-as-errors",
             HERE / "Installer.swift", work / "Release.swift"]
    run(*swift, HERE / "main.swift", "-o", exe)
    # Ad hoc only. No Developer ID, keychain lookup or network timestamp.
    run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", app)
    run("/usr/bin/codesign", "--verify", "--strict", app)
    run(exe, "--check")
    if "--test" in sys.argv:
        run(*swift, HERE / "Tests.swift", "-o", work / "Tests")
        run(work / "Tests", folder)

    setup = work / f"PotatoKey-Setup-{VERSION}-macOS-arm64.zip"
    entries = [(str(p.relative_to(work)), p.read_bytes(), 0o755 if p == exe else 0o644)
               for p in app.rglob("*") if p.is_file()]
    for p in (ROOT / "LICENSE", ROOT / "THIRD_PARTY_NOTICES.md", HERE / "README.md"):
        entries.append((p.name, p.read_bytes(), 0o644))
    archive(setup, entries)
    source = work / "source"
    sources = work / f"{NAME}-macOS-source.zip"
    archive(sources, [(f"{NAME}/" + str(p.relative_to(source)), p.read_bytes(), 0o644)
                      for p in source.rglob("*") if p.is_file() and "dist" not in p.relative_to(source).parts])
    OUT.mkdir(parents=True, exist_ok=True)
    digest = []
    for p in (work / (NAME + ".zip"), setup, sources):
        with zipfile.ZipFile(p) as z:
            if z.testzip() is not None:
                raise ValueError(p.name)
        digest.append(hashlib.sha256(p.read_bytes()).hexdigest() + "  " + p.name)
        p.replace(OUT / p.name)
    (OUT / "SHA256SUMS").write_text("\n".join(digest) + "\n")
    print(OUT, *digest, sep="\n")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--test"]):
        sys.exit("usage: python3 potatokey-setup/macos/build.py [--test]")
    (ROOT / "dist").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "dist") as tmp:
        build(Path(tmp))
