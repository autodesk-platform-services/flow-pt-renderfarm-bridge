#!/usr/bin/env python
"""
scene_maya.py  (run with `mayapy`, NOT the system python)

Builds a tiny self-contained Maya scene (poly sphere + directional light +
camera, with the sphere keyframed to rotate) and saves it as a Maya ASCII (.ma)
file. Render globals are set for the built-in **Maya Software** renderer writing
padded PNG frames, so the scene can be rendered headless on a Deadline Cloud
worker with:

    Render -r sw -s <frame> -e <frame> -rd <out_dir> "<scene.ma>"

It needs no extra renderer license — Maya Software is included with Maya's
usage-based license.

Usage:
    mayapy scene_maya.py /path/to/output/scene.ma [shape]

shape is one of "sphere" (default), "cube", "cone", "torus", "cylinder".
"""
import sys

import maya.standalone
maya.standalone.initialize(name="python")

import maya.cmds as cmds  # noqa: E402  (must import after standalone.initialize)

_BUILDERS = {
    "sphere": lambda: cmds.polySphere(name="testSphere", radius=1.0),
    "cube": lambda: cmds.polyCube(name="testCube", width=1.5, height=1.5, depth=1.5),
    "cone": lambda: cmds.polyCone(name="testCone", radius=1.0, height=2.0),
    "torus": lambda: cmds.polyTorus(name="testTorus", radius=1.0, sectionRadius=0.35),
    "cylinder": lambda: cmds.polyCylinder(name="testCylinder", radius=0.8, height=2.0),
}


def build(out_scene, shape="sphere"):
    cmds.file(new=True, force=True)

    # --- Geometry: a poly shape, keyframed to spin so frames differ ---
    if shape not in _BUILDERS:
        sys.exit(f"unknown shape {shape!r}; choose one of {sorted(_BUILDERS)}")
    obj_tf, _ = _BUILDERS[shape]()
    cmds.setKeyframe(obj_tf, attribute="rotateY", t=1, v=0)
    cmds.setKeyframe(obj_tf, attribute="rotateY", t=10, v=180)

    # --- Light ---
    key_shape = cmds.directionalLight(name="keyLight", intensity=1.3)
    key_tf = cmds.listRelatives(key_shape, parent=True)[0]
    cmds.setAttr(key_tf + ".rotate", -45, -35, 0, type="double3")

    # --- Camera framing the sphere; make it the only renderable camera ---
    cam_tf, cam_shape = cmds.camera(name="renderCam")
    cmds.setAttr(cam_tf + ".translate", 0, 1.5, 6, type="double3")
    cmds.setAttr(cam_tf + ".rotate", -12, 0, 0, type="double3")
    cmds.setAttr(cam_shape + ".renderable", 1)
    for default_cam in ("perspShape", "topShape", "frontShape", "sideShape"):
        if cmds.objExists(default_cam):
            cmds.setAttr(default_cam + ".renderable", 0)

    # --- Render globals: Maya Software, PNG, padded per-frame filenames ---
    cmds.setAttr("defaultRenderGlobals.currentRenderer", "mayaSoftware", type="string")
    cmds.setAttr("defaultRenderGlobals.imageFormat", 32)        # 32 = PNG
    cmds.setAttr("defaultRenderGlobals.imageFilePrefix", "frame", type="string")
    cmds.setAttr("defaultRenderGlobals.animation", 1)
    cmds.setAttr("defaultRenderGlobals.putFrameBeforeExt", 1)   # frame.####.png
    cmds.setAttr("defaultRenderGlobals.periodInExt", 1)
    cmds.setAttr("defaultRenderGlobals.extensionPadding", 4)
    cmds.setAttr("defaultResolution.width", 320)
    cmds.setAttr("defaultResolution.height", 240)
    cmds.setAttr("defaultResolution.deviceAspectRatio", 320.0 / 240.0)

    cmds.file(rename=out_scene)
    cmds.file(save=True, type="mayaAscii")
    print("scene_maya.py: saved scene to %s" % out_scene)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: mayapy scene_maya.py <output_scene.ma> [shape]")
    build(sys.argv[1], *sys.argv[2:3])
