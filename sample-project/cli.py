#!/usr/bin/env python3
"""
Command line front end for the render farm pipeline.

    ./sample-project/cli.py farms                                   # what's usable here
    ./sample-project/cli.py status --farm tractor
    ./sample-project/cli.py submit --version 1234 --farm tractor --watch --finalize
    ./sample-project/cli.py submit --version 1234 --farm deadline-cloud --bundle maya --watch --finalize
    ./sample-project/cli.py finalize --version 1234 --job 12
    ./sample-project/cli.py pending
"""

import argparse
import json
import os
import sys

# The shared library lives one level up, at the repo root.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fptfarm import fpt, pipeline, registry  # noqa: E402
from fptfarm.farms import FARM_NAMES, get_farm, list_farms  # noqa: E402


def cmd_farms(args):
    for f in list_farms():
        mark = "OK " if f["available"] else "-- "
        print(f"  {mark} {f['farm']:9s} {f['reason']}")
        print(f"          bundles: {', '.join(f['bundles']) or 'n/a'}")


def cmd_status(args):
    print(json.dumps(get_farm(args.farm).farm_status(), indent=2))


def cmd_submit(args):
    info = pipeline.submit(args.version, args.farm, bundle=args.bundle,
                           writeback=not args.no_writeback)
    print(json.dumps(info, indent=2))
    if not (args.watch or args.finalize):
        print(f"\nSubmitted. Finalize later with:\n"
              f"  ./sample-project/cli.py finalize --version {args.version} --job {info['job_id']}")
        return
    st = pipeline.watch(info["job_id"], args.farm, timeout=args.timeout,
                        interval=args.interval)
    print(f"  Job {info['job_id']} finished: {st.state}")
    if args.finalize:
        result = pipeline.finalize(args.version, info["job_id"], args.farm)
        print(json.dumps(result, indent=2))
        sys.exit(0 if result.get("succeeded") else 1)


def cmd_finalize(args):
    print(json.dumps(pipeline.finalize(args.version, args.job, args.farm), indent=2))


def cmd_init_fields(args):
    fpt.ensure_render_status_field(fpt.connect())


def cmd_pending(args):
    entries = registry.load()
    if not entries:
        print("  (nothing pending)")
    for e in entries:
        print(f"  {e['farm']:9s} {e['job_id']:40s} -> Version {e['version_id']}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("farms", help="list farms and availability").set_defaults(fn=cmd_farms)

    p = sub.add_parser("status", help="farm health")
    p.add_argument("--farm", required=True, choices=FARM_NAMES)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("submit", help="render a Flow PT Version")
    p.add_argument("--version", type=int, required=True, dest="version")
    p.add_argument("--farm", required=True, choices=FARM_NAMES)
    p.add_argument("--bundle", default=None)
    p.add_argument("--watch", action="store_true")
    p.add_argument("--finalize", action="store_true")
    p.add_argument("--no-writeback", action="store_true")
    p.add_argument("--timeout", type=int, default=3600)
    p.add_argument("--interval", type=int, default=10)
    p.set_defaults(fn=cmd_submit)

    p = sub.add_parser("finalize", help="publish a finished job to Flow PT")
    p.add_argument("--version", type=int, required=True, dest="version")
    p.add_argument("--job", required=True)
    p.add_argument("--farm", default=None, choices=(None,) + FARM_NAMES)
    p.set_defaults(fn=cmd_finalize)

    sub.add_parser("pending", help="jobs awaiting finalize").set_defaults(fn=cmd_pending)

    sub.add_parser(
        "init-fields",
        help="create the Version 'RenderStatus' column (needs schema-write rights)",
    ).set_defaults(fn=cmd_init_fields)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
