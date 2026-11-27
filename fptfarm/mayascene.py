"""
Shared helper for the local-Maya bundle used by both tractor and deadline-local.

Builds the scene ONCE on the submitting machine via mayapy, exactly like the
prman bundle writes its RIBs at submit time rather than as a farm task. That
sidesteps needing a "build, then fan out" dependency between farm tasks --
Tractor's own subtask ordering runs children BEFORE the parent's cmds, the
opposite of what a build-then-render step would need.
"""

import os
import subprocess

from . import config


def build(out_scene, shape="sphere", log=print):
    """Run scenes/scene_maya.py under mayapy to produce out_scene (a .ma file).

    shape: "sphere" (default), "cube", "cone", "torus" or "cylinder".
    """
    if not os.path.isfile(config.MAYAPY):
        raise RuntimeError(f"mayapy not found at {config.MAYAPY}")
    script = os.path.join(config.SCENES_DIR, "scene_maya.py")
    r = subprocess.run([config.MAYAPY, script, out_scene, shape],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.isfile(out_scene):
        raise RuntimeError(f"mayapy scene build failed:\n{(r.stderr or r.stdout)[-800:]}")
    log(f"  Maya scene built ({shape}) -> {out_scene}")
    return out_scene
