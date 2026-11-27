"""
On-premise Deadline (Deadline 10) backend.

Talks to a local Deadline Repository through the `deadlinecommand` CLI. Shares
a brand with Deadline Cloud and nothing else: different CLI, different job
format, different auth, and output is plain key=value text rather than JSON.

Workers write to local/shared storage, so fetch_outputs is a glob rather than
a download.

Two bundles:
    prman        real RenderMan render, one task per frame (needs RMANTREE)
    commandline  an echo job, for proving the farm works with no dependencies
"""

import glob
import os
import re
import stat
import subprocess
import sys

from .. import config, mayascene
from .base import (Farm, JobStatus, Submission,
                   PENDING, RUNNING, SUCCEEDED, FAILED, CANCELED)

# Deadline job Status -> ours. 'Active' is ambiguous: it covers both queued and
# rendering, so it's resolved using the chunk counts in _state_from().
_STATE_MAP = {
    "Completed": SUCCEEDED,
    "Failed": FAILED,
    "Deleted": CANCELED,
    "Suspended": PENDING,
    "Pending": PENDING,
    "Idle": PENDING,
}

DEADLINE_ROOT = os.environ.get(
    "DEADLINE_LOCAL_ROOT", "/Applications/Thinkbox/Deadline10")
DEADLINE_COMMAND = os.environ.get(
    "DEADLINE_COMMAND", os.path.join(DEADLINE_ROOT, "Resources", "deadlinecommand"))


class DeadlineLocalFarm(Farm):
    name = "deadline-local"
    bundles = ("prman", "maya", "commandline")

    # ---------------------------------------------------------------- setup --
    def available(self):
        if not os.path.isfile(DEADLINE_COMMAND):
            return False, f"deadlinecommand not found at {DEADLINE_COMMAND}"
        try:
            root = self._cmd(["-GetRepositoryRoot"]).strip()
        except Exception as exc:
            return False, f"deadlinecommand failed: {exc}"
        if not root or not os.path.isdir(root):
            return False, f"repository root not reachable: {root!r}"
        try:
            # Cheap query that must hit MongoDB -- proves the DB link, not just
            # that the repository directory exists on disk.
            self._cmd(["-Pools"])
        except Exception as exc:
            return False, f"repository found but database unreachable: {exc}"
        workers = [w for w in self._cmd(["-GetSlaveNames"]).splitlines() if w.strip()]
        if not workers:
            return True, f"repository {root}, but NO workers registered"
        return True, f"repository {root}, {len(workers)} worker(s)"

    # --------------------------------------------------------------- submit --
    def submit(self, version, bundle="prman", log=print,
               width=480, height=360, pixelvariance=0.05, threads=2,
               priority=50, **params):
        if bundle not in self.bundles:
            raise ValueError(f"bundle must be one of {self.bundles}")

        vid = version["id"]
        name = version.get("code") or f"version-{vid}"
        first, last = version.get("sg_first_frame"), version.get("sg_last_frame")
        start = int(first) if first is not None else 1
        end = int(last) if last is not None else 8

        out_dir = config.work_path(f"deadline_local_{bundle}_{vid}")

        extra_props = []

        if bundle == "prman":
            sys.path.insert(0, config.SCENES_DIR)
            import scene_prman
            frames = list(range(start, end + 1))
            scene_prman.write_ribs(out_dir, frames, width, height, pixelvariance)
            executable = self._write_render_wrapper(out_dir, threads)
            arguments = "<STARTFRAME>"
            output_glob = os.path.join(out_dir, "frame.*.png")
            log(f"  prman render: {name} frames {start}-{end} "
                f"({len(frames)} tasks) -> {out_dir}")
        elif bundle == "maya":
            scene = mayascene.build(os.path.join(out_dir, "scene.ma"),
                                    shape=params.get("shape", "sphere"), log=log)
            executable = self._write_maya_render_wrapper(out_dir, scene)
            arguments = "<STARTFRAME>"
            output_glob = os.path.join(out_dir, "frame.*.png")
            log(f"  Maya render: {name} frames {start}-{end} -> {out_dir}")
            # A desktop Maya install holds ONE seat, unlike prman's floating
            # multi-seat licence (see the Tractor backend for the same
            # reasoning). With a single Worker this is moot, but pin it
            # explicitly so scaling Workers later doesn't launch several
            # 'maya -batch' processes that hang contending for that seat.
            extra_props = ["ConcurrentTasks=1"]
        else:
            executable = "/bin/echo"
            arguments = "frame <STARTFRAME> of Flow PT version %d" % vid
            output_glob = os.path.join(out_dir, "*")
            log(f"  commandline job: {name} frames {start}-{end}")

        cmd = [
            "-SubmitCommandLineJob",
            "-executable", executable,
            "-arguments", arguments,
            "-frames", f"{start}-{end}",
            "-chunksize", "1",
            "-name", f"Flow PT v{vid} {name}",
            "-priority", str(priority),
        ]
        for prop in extra_props:
            cmd += ["-prop", prop]
        out = self._cmd(cmd)
        if "Result=Success" not in out:
            raise RuntimeError(f"deadlinecommand submit failed:\n{out.strip()}")
        m = re.search(r"^JobID=([0-9a-f]{24})", out, re.M)
        if not m:
            raise RuntimeError(f"submitted, but no JobID in output:\n{out.strip()}")

        return Submission(farm=self.name, job_id=m.group(1),
                          output_glob=output_glob,
                          detail={"bundle": bundle})

    def _write_render_wrapper(self, out_dir, threads):
        """A tiny per-frame render script.

        Deadline substitutes <STARTFRAME> with the raw frame number, but the RIBs
        are zero-padded (frame.0001.rib), and prman needs RMANTREE in its own
        environment -- Workers do not inherit the submitting shell. Doing both in
        a wrapper avoids quoting a shell one-liner through deadlinecommand.
        """
        licence = config.pixar_license()
        path = os.path.join(out_dir, "render_frame.sh")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\nset -e\n")
            fh.write(f'export RMANTREE="{config.RMANTREE}"\n')
            if licence:
                fh.write(f'export PIXAR_LICENSE_FILE="{licence}"\n')
            fh.write('F=$(printf "%04d" "$1")\n')
            fh.write(f'exec "$RMANTREE/bin/prman" -t:{threads} -progress '
                     f'"{out_dir}/frame.$F.rib"\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        return path

    def _write_maya_render_wrapper(self, out_dir, scene):
        """A tiny per-frame render script, mirroring _write_render_wrapper.

        Maya's -s/-e take a plain frame number -- no zero-padding needed,
        unlike the prman wrapper's RIBs.
        """
        path = os.path.join(out_dir, "render_frame.sh")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\nset -e\n")
            fh.write(f'exec "{config.MAYA_RENDER}" -r sw -s "$1" -e "$1" '
                     f'-rd "{out_dir}" "{scene}"\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        return path

    # --------------------------------------------------------------- status --
    def status(self, job_id):
        fields = self._parse_kv(self._cmd(["-GetJob", job_id]))
        if not fields:
            raise RuntimeError(f"Deadline doesn't know job {job_id}.")

        total = _int(fields.get("TaskCount"))
        done = _int(fields.get("CompletedChunks"))
        failed = _int(fields.get("FailedChunks"))
        rendering = _int(fields.get("RenderingChunks"))
        queued = _int(fields.get("QueuedChunks"))
        raw = fields.get("Status", "")

        return JobStatus(
            farm=self.name, job_id=job_id,
            state=self._state_from(raw, rendering), raw_state=raw,
            total_tasks=total, done_tasks=done, error_tasks=failed,
            active_tasks=rendering,
            run_time=_elapsed(fields.get("StartedDateTime"),
                              fields.get("CompletedDateTime")),
            detail={"queued": queued, "name": fields.get("Name", "")},
        )

    @staticmethod
    def _state_from(raw, rendering):
        if raw in _STATE_MAP:
            return _STATE_MAP[raw]
        if raw == "Active":
            # 'Active' spans queued and rendering; the chunk counts disambiguate.
            return RUNNING if rendering else PENDING
        return PENDING

    def task_errors(self, job_id):
        try:
            out = self._cmd(["-GetJobErrorReports", job_id])
        except RuntimeError:
            return []
        return [ln for ln in out.splitlines() if ln.strip()][:10]

    # -------------------------------------------------------------- outputs --
    def fetch_outputs(self, job_id, output_glob, log=print):
        """Workers write to local/shared storage -- nothing to download."""
        return sorted(glob.glob(output_glob))

    # ----------------------------------------------------------------- farm --
    def farm_status(self):
        ok, reason = self.available()
        if not ok:
            return {"farm": self.name, "available": False, "reason": reason}
        workers = [w for w in self._cmd(["-GetSlaveNames"]).splitlines() if w.strip()]
        return {
            "farm": self.name, "available": True,
            "repository": self._cmd(["-GetRepositoryRoot"]).strip(),
            "workers": workers,
            "pools": [p for p in self._cmd(["-Pools"]).splitlines() if p.strip()],
        }

    # ------------------------------------------------------------- internal --
    @staticmethod
    def _cmd(args):
        """Run deadlinecommand and return stdout.

        stdout only, deliberately: every invocation writes a harmless
        'ln: .../Resources: Permission denied' line to stderr because it tries
        to create a symlink inside its root-owned app bundle. Mixing that into
        the output would corrupt the key=value parsing.
        """
        r = subprocess.run([DEADLINE_COMMAND] + list(args),
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(
                f"deadlinecommand {args[0]} failed ({r.returncode}): "
                f"{(r.stdout or r.stderr or '').strip()[:200]}")
        return r.stdout

    @staticmethod
    def _parse_kv(text):
        out = {}
        for line in text.splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
        return out


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _elapsed(started, completed):
    """Seconds between two Deadline timestamps ('Aug 03/26  14:55:18').

    Deadline writes 'Jan 01/01  00:00:00' for 'never', which must not be read
    as a real date.
    """
    import datetime
    fmt = "%b %d/%y %H:%M:%S"

    def parse(s):
        if not s or s.startswith("Jan 01/01"):
            return None
        try:
            return datetime.datetime.strptime(" ".join(s.split()), fmt)
        except ValueError:
            return None

    a, b = parse(started), parse(completed)
    return (b - a).total_seconds() if a and b else None
