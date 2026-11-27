#!/usr/bin/env python3
"""
Local poller: watches Flow PT for Versions queued for a local render farm.

Flow PT's own Action Menu Items are webhooks -- Flow PT's servers POST to a
URL you register, which means that URL has to be publicly reachable. This
project's farms (Tractor, Backburner, on-premise Deadline) only run locally,
with no public endpoint, so this flips the direction: the artist sets two
fields on a Version from the normal Flow PT web UI --

    Submit Render (sg_submit_render, checkbox)
    Render Farm   (sg_render_farm, dropdown: tractor / backburner /
                   deadline-local)

-- and this script polls for that combination and submits, the same way a
Tractor blade or Deadline Worker already polls for work rather than being
pushed to. AWS Deadline Cloud isn't in the farm list here: it already has its
own native Flow PT integration (Farm/Queue/Budget entities), so it doesn't
need this.

Watches each job through to completion and finalizes it automatically --
attaching frames, a thumbnail and the review movie, and setting the linked
Task to "Render Ready for Review" -- the same as `sample-project/cli.py submit --watch
--finalize`. The checkbox is cleared as soon as the job is submitted, not
after it finishes: watching can take a long time, and the checkbox's only
job is "has this been queued", not "is this done". A submit failure is
written back as a Note on the Version; a watch/finalize failure is written
back as a Note too, but by then the job already exists on the farm, so it's
still visible via `sample-project/cli.py pending` / `sample-project/cli.py finalize` for a manual retry.

Handles one job at a time -- watching blocks the poll loop, so a Version
queued while another job is being watched won't be picked up until that
watch finishes (or times out).

Run:
    ./sample-project/fpt_render_poller.py                  # polls every 120s
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Line-buffer stdout even when redirected to a file (nohup, launchd, etc.) --
# otherwise print() output sits in Python's buffer and a log file looks empty
# until the buffer fills or the process exits, which makes a hung/stale run
# look identical to a silently-working one.
sys.stdout.reconfigure(line_buffering=True)

from fptfarm import fpt, pipeline      # noqa: E402
from fptfarm.farms import FARM_NAMES   # noqa: E402

# Deadline Cloud already has its own native Flow PT integration -- this
# poller is only for farms with no other way to trigger from the web UI.
LOCAL_FARMS = [f for f in FARM_NAMES if f != "deadline-cloud"]

POLL_INTERVAL = int(os.environ.get("FPT_POLL_INTERVAL", "120"))
WATCH_TIMEOUT = int(os.environ.get("FPT_WATCH_TIMEOUT", "3600"))
WATCH_INTERVAL = int(os.environ.get("FPT_WATCH_INTERVAL", "10"))

VERSION_FIELDS = ["code", "sg_render_farm", "project"]


def find_queued(sg):
    return sg.find("Version",
                   [["sg_submit_render", "is", True],
                    ["sg_render_farm", "in", LOCAL_FARMS]],
                   VERSION_FIELDS)


def handle(sg, version):
    vid = version["id"]
    farm = version["sg_render_farm"]
    print(f"Version {vid} '{version.get('code')}' queued for {farm}")
    try:
        info = pipeline.submit(vid, farm, sg=sg)
    except Exception as exc:
        print(f"  submit failed: {exc}", file=sys.stderr)
        fpt.add_note(sg, version, "Render farm submission failed",
                    f"Tried to submit Version {vid} to {farm}: {exc}")
        sg.update("Version", vid, {"sg_submit_render": False})
        return

    sg.update("Version", vid, {"sg_submit_render": False})
    print(f"  -> {info['job_id']}")

    try:
        pipeline.watch(info["job_id"], farm, timeout=WATCH_TIMEOUT,
                       interval=WATCH_INTERVAL)
        result = pipeline.finalize(vid, info["job_id"], farm, sg=sg)
        print(f"  finalize: {result}")
    except Exception as exc:
        print(f"  watch/finalize failed: {exc}", file=sys.stderr)
        fpt.add_note(sg, version, "Render farm finalize failed",
                    f"Job {info['job_id']} on {farm} for Version {vid}: {exc}")


def main():
    sg = fpt.connect()
    print(f"Polling every {POLL_INTERVAL}s for Versions with Submit Render "
         f"checked, farm in {LOCAL_FARMS}")
    while True:
        for version in find_queued(sg):
            handle(sg, version)
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
