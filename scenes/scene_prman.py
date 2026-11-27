#!/usr/bin/env python3
"""
RIB generator for the Tractor prman bundle.

Writes one RenderMan .rib per frame describing a small animated scene: a
coloured sphere orbiting above a grey floor, lit by a dome light and rendered
with PxrPathTracer. Each RIB is fully self-contained, so a Tractor task can
render it with nothing but `prman <file>.rib`.

The output is PNG (rather than EXR) because the frames are uploaded straight
to Flow PT as a thumbnail and stitched into a review movie.

Usage:
    python3 scene_prman.py --outdir renders/v1234 --frames 1-8
"""

import argparse
import math
import os

# Sphere orbit geometry, in world units.
ORBIT_RADIUS = 2.6
ORBIT_HEIGHT = 0.35
SPHERE_RADIUS = 1.0
FLOOR_Y = -1.0


def parse_frame_range(spec):
    """'1-8' or '1,3,5' or '4' -> sorted list of ints."""
    frames = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part.lstrip("-"):
            lo, hi = part.split("-", 1)
            frames.update(range(int(lo), int(hi) + 1))
        else:
            frames.add(int(part))
    if not frames:
        raise ValueError(f"no frames parsed from {spec!r}")
    return sorted(frames)


def rib_for_frame(frame, first, last, outdir, width, height, pixelvariance):
    """Return the RIB text for one frame of the orbit animation."""
    # Normalised time over the sequence -> one full orbit, so the movie loops.
    span = max(1, last - first + 1)
    t = (frame - first) / float(span)
    angle = 2.0 * math.pi * t

    x = ORBIT_RADIUS * math.sin(angle)
    z = ORBIT_RADIUS * math.cos(angle)
    y = ORBIT_HEIGHT + 0.45 * math.sin(2.0 * angle)  # gentle bob

    image = os.path.join(outdir, f"frame.{frame:04d}.png")

    return f"""##RenderMan RIB
version 3.04

# --- output ---------------------------------------------------------------
Display "{image}" "png" "rgba"
Format {width} {height} 1
PixelVariance {pixelvariance}
Integrator "PxrPathTracer" "PxrPathTracer" "int maxIndirectBounces" [5]
Hider "raytrace" "int incremental" [1]

# --- camera (world-to-camera transform) ------------------------------------
Projection "perspective" "fov" [42]
Rotate -12 1 0 0
Translate 0 -0.9 8.5

WorldBegin

    # Dome light, deliberately left VISIBLE to camera so it paints an opaque
    # sky. Hiding it (Attribute "visibility" "int camera" [0]) leaves the
    # background transparent, which looks white in a viewer but flattens to
    # BLACK when the frames are encoded to yuv420p for the review movie.
    AttributeBegin
        Rotate -90 1 0 0
        Light "PxrDomeLight" "domeLight" "float intensity" [1.1]
    AttributeEnd

    # key light picking out the sphere
    AttributeBegin
        Attribute "visibility" "int camera" [0]
        Translate 4 6 -4
        Rotate -50 1 0 0
        Scale 4 4 1                     # PxrRectLight is a unit quad sized by transform
        Light "PxrRectLight" "keyLight" "float intensity" [12]
    AttributeEnd

    # floor
    AttributeBegin
        Bxdf "PxrSurface" "floorSurf"
            "color diffuseColor" [0.32 0.33 0.36]
            "float specularRoughness" [0.4]
        Translate 0 {FLOOR_Y} 0
        Rotate -90 1 0 0
        Polygon "P" [-30 -30 0  30 -30 0  30 30 0  -30 30 0]
    AttributeEnd

    # orbiting sphere -- this is what moves frame to frame
    AttributeBegin
        Bxdf "PxrSurface" "ballSurf"
            "color diffuseColor" [0.85 0.28 0.12]
            "float specularRoughness" [0.18]
        Translate {x:.5f} {y:.5f} {z:.5f}
        Sphere {SPHERE_RADIUS} {-SPHERE_RADIUS} {SPHERE_RADIUS} 360
    AttributeEnd

WorldEnd
"""


def write_ribs(outdir, frames, width, height, pixelvariance):
    """Write one RIB per frame. Returns [(frame, rib_path, image_path), ...]."""
    outdir = os.path.abspath(outdir)
    os.makedirs(outdir, exist_ok=True)
    first, last = frames[0], frames[-1]

    written = []
    for frame in frames:
        rib_path = os.path.join(outdir, f"frame.{frame:04d}.rib")
        with open(rib_path, "w") as fh:
            fh.write(rib_for_frame(frame, first, last, outdir,
                                   width, height, pixelvariance))
        written.append((frame, rib_path, os.path.join(outdir, f"frame.{frame:04d}.png")))
    return written


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--outdir", required=True, help="directory for .rib and .png files")
    ap.add_argument("--frames", default="1-8", help="frame range, e.g. '1-8' (default)")
    ap.add_argument("--width", type=int, default=480)
    ap.add_argument("--height", type=int, default=360)
    ap.add_argument("--pixelvariance", type=float, default=0.05,
                    help="lower = cleaner and slower (default 0.05)")
    args = ap.parse_args()

    written = write_ribs(args.outdir, parse_frame_range(args.frames),
                         args.width, args.height, args.pixelvariance)
    for frame, rib, png in written:
        print(f"frame {frame:4d}  {rib}  ->  {os.path.basename(png)}")
    print(f"\n{len(written)} RIB(s) written to {os.path.abspath(args.outdir)}")


if __name__ == "__main__":
    main()
