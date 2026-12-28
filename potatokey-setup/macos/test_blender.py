# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the released add-on ZIP in an isolated, offline Blender background process."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def launch(blender, archive):
    with tempfile.TemporaryDirectory(prefix="PotatoKey-") as tmp:
        home = Path(tmp).resolve()
        # macOS asks for special folders before Blender initializes Python.
        for name in ("Documents", "Desktop", "Downloads", "Movies", "Music", "Pictures", "Library"):
            (home / name).mkdir()
        profile = home / "Blender 配置"
        for path in [home / "tmp", profile / "config", profile / "scripts", profile / "datafiles"]:
            path.mkdir(parents=True)
        env = dict(PATH="/usr/bin:/bin", HOME=str(home), CFFIXED_USER_HOME=str(home),
                   TMPDIR=str(home / "tmp"), BLENDER_USER_RESOURCES=str(profile),
                   BLENDER_USER_CONFIG=str(profile / "config"), BLENDER_USER_SCRIPTS=str(profile / "scripts"),
                   BLENDER_USER_DATAFILES=str(profile / "datafiles"), BLENDER_USER_EXTENSIONS=str(profile / "extensions"))
        subprocess.run([Path(blender).resolve(), "--background", "--factory-startup", "--offline-mode",
                        "--disable-autoexec", "--threads", "1", "--python-exit-code", "1",
                        "--python", Path(__file__).resolve(), "--", home, Path(archive).resolve()],
                       env=env, cwd=home, check=True, timeout=90)


def smoke(home, archive):
    import addon_utils
    import bpy

    if sys.flags.optimize:
        raise RuntimeError("Run Blender with Python assertions enabled")
    assert bpy.app.background and not bpy.app.online_access and bpy.app.version >= (5, 3, 0)
    assert Path.cwd() == home == Path(os.environ["HOME"])
    for resource in ["CONFIG", "SCRIPTS", "DATAFILES"]:
        assert Path(bpy.utils.user_resource(resource)).resolve().is_relative_to(home)
    scripts = Path(bpy.utils.user_resource("SCRIPTS"))
    assert not (scripts / "addons/potato_motion").exists()
    assert bpy.ops.preferences.addon_install(filepath=str(archive), overwrite=False) == {"FINISHED"}
    print("PASS isolated install from disk", bpy.app.version_string)
    for _ in range(2):
        pm = addon_utils.enable("potato_motion", default_set=True)
        assert pm and Path(pm.__file__).resolve() == scripts / "addons/potato_motion/__init__.py"
        assert pm.on_load in bpy.app.handlers.load_pre and hasattr(bpy.types.Object, "pm_span")
        assert not bpy.app.timers.is_registered(pm.updates.periodic)
        assert bpy.ops.pm.view.get_rna_type().identifier == "PM_OT_view"
        for code in ["EN", "ZH"]:
            assert bpy.ops.pm.language(code=code) == {"FINISHED"}
            assert pm.language.current(bpy.context) == code
        assert pm.time_label(49, 24, full=True) == "00:00:02:01"
        # A detached F-Curve exercises real Blender keyframe handles without any scene edits.
        action = bpy.data.actions.new("Test")
        slot = action.slots.new(id_type="SCENE", name="Test")
        strip = action.layers.new("Test").strips.new(type="KEYFRAME")
        curve = strip.channelbag(slot, ensure=True).fcurves.new("frame_start")
        keys = curve.keyframe_points
        for frame in (1, 13, 25):
            keys.insert(frame, frame * 2).interpolation = "LINEAR"
        assert pm.workflow.side_values(keys, 1, True, 24)[0] == 48
        pm.apply_ease(keys, {1}, "f9")
        curve.update()
        assert [tuple(k.co) for k in keys] == [(1, 2), (13, 26), (25, 50)]
        assert tuple(keys[1].handle_left) == (9, 26) and tuple(keys[1].handle_right) == (17, 26)
        assert pm.workflow.side_values(keys, 1, False, 24)[0] == 0
        bpy.data.actions.remove(action)
        addon_utils.disable("potato_motion", default_set=True)
        assert pm.on_load not in bpy.app.handlers.load_pre and not hasattr(bpy.types.Object, "pm_span")
        print("PASS", pm.bl_info["version"], "register, language, timecode, easing, velocity, unregister")


if __name__ == "__main__":
    if "bpy" in sys.modules:
        smoke(*map(Path, sys.argv[sys.argv.index("--")+1:]))
    else:
        launch(*sys.argv[1:])
