"""
Autodesk Backburner backend (local render management server).

Talks to a local Backburner Manager/Server through the `cmdjob` CLI. Unlike
Deadline's `deadlinecommand -GetJob`, Backburner ships no job-query API and its
`Network/Jobs/` spool is root-owned, so job status is read back from the
server's own text log (`backburnerServer.log`), correlated by job name. That
log is a single append-only stream shared by every job on the box; jobs are
dispatched one at a time per server process, so the block between this job's
"received and ready" line and the next "Application is down" belongs to it.

One bundle:
    maya  local Maya batch render, one task per frame (needs a licensed
          desktop Maya -- see fptfarm/mayascene.py)
"""

import os
import re
import stat
import subprocess

from .. import config, mayascene
from .base import (Farm, JobStatus, Submission,
                   PENDING, RUNNING, SUCCEEDED, FAILED)

_SUBMITTED_RE = re.compile(r"Successfully submitted job (\d+)")
_BLOCK_DONE_RE = re.compile(r"Block of (\d+) task\(s\) completed")


class BackburnerFarm(Farm):
    name = "backburner"
    bundles = ("maya",)

    # ---------------------------------------------------------------- setup --
    def available(self):
        if not os.path.isfile(config.CMDJOB):
            return False, f"cmdjob not found at {config.CMDJOB}"
        if not self._pgrep("backburnerManager"):
            return False, "backburnerManager is not running"
        if not self._pgrep("backburnerServer"):
            return False, "backburnerServer is not running"
        return True, "manager and server running"

    # --------------------------------------------------------------- submit --
    def submit(self, version, bundle="maya", log=print,
               priority=50, **params):
        if bundle not in self.bundles:
            raise ValueError(f"bundle must be one of {self.bundles}")

        vid = version["id"]
        name = version.get("code") or f"version-{vid}"
        first, last = version.get("sg_first_frame"), version.get("sg_last_frame")
        start = int(first) if first is not None else 1
        end = int(last) if last is not None else 8
        num_tasks = end - start + 1

        out_dir = config.work_path(f"backburner_{bundle}_{vid}")
        scene = mayascene.build(os.path.join(out_dir, "scene.ma"),
                                shape=params.get("shape", "sphere"), log=log)
        executable = self._write_maya_render_wrapper(out_dir, scene)
        output_glob = os.path.join(out_dir, "frame.*.png")
        log(f"  Maya render: {name} frames {start}-{end} -> {out_dir}")

        job_name = f"Flow PT v{vid} {name}"
        cmd = [
            config.CMDJOB,
            f"-jobName:{job_name}",
            f"-description:Backburner {bundle} render for Flow PT version {vid}",
            f"-numTasks:{num_tasks}",
            f"-tp_start:{start}",
            "-tp_jump:1",
            f"-priority:{priority}",
            # A desktop Maya install holds ONE licence seat. cmdjob may
            # otherwise spread a job's tasks across both local server
            # processes, launching concurrent 'maya -batch' runs that hang
            # contending for that seat (same failure mode documented for the
            # tractor/deadline-local Maya bundles) -- pin this job to one
            # server so its tasks run serially.
            "-serverCount:1",
            "-leaveInQueue",
            executable, "%tp1",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        m = _SUBMITTED_RE.search(r.stdout)
        if not m:
            raise RuntimeError(
                f"cmdjob submit failed:\n{(r.stdout or r.stderr).strip()[:500]}")

        # cmdjob has no job-query API, so the frame range and job name --
        # needed to find and bound this job's block in the server log -- are
        # carried inside job_id itself rather than through a farm-specific
        # side channel.
        job_id = f"{m.group(1)}|{start}-{end}|{job_name}"
        return Submission(farm=self.name, job_id=job_id,
                          output_glob=output_glob, detail={"bundle": bundle})

    def _write_maya_render_wrapper(self, out_dir, scene):
        """A tiny per-frame render script.

        cmdjob substitutes %tp1 with the raw frame number via -tp_start/-tp_jump;
        Maya's -s/-e take that directly, no padding needed.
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
        _numeric, framerange, job_name = job_id.split("|", 2)
        start, end = (int(x) for x in framerange.split("-"))
        total = end - start + 1

        lines = self._read_log()
        start_marker = f"Job '{job_name}' received and ready"
        start_idx = None
        for i, line in enumerate(lines):
            if start_marker in line:
                start_idx = i  # keep the LAST match -- most recent submission
        if start_idx is None:
            return JobStatus(farm=self.name, job_id=job_id, state=PENDING,
                             raw_state="queued", total_tasks=total)

        assigned = done = errors = 0
        terminal = success = False
        for line in lines[start_idx + 1:]:
            m = _BLOCK_DONE_RE.search(line)
            if "New task assigned:" in line:
                assigned += 1
            elif m:
                # A block can report more than one task at once, e.g. when two
                # frames finish close together -- 'Block of 2 task(s) completed'.
                done += int(m.group(1))
            elif " ERR " in line and ("Task error" in line or "abnormally" in line):
                errors += 1
            elif "Received End of Job command" in line:
                success = True
            elif "Application is down" in line:
                terminal = True
                break

        if terminal:
            state = SUCCEEDED if success and not errors else FAILED
            raw = "done" if success else "failed"
        elif assigned:
            state = RUNNING
            raw = "dispatching"
        else:
            state = PENDING
            raw = "queued"

        return JobStatus(
            farm=self.name, job_id=job_id, state=state, raw_state=raw,
            total_tasks=total, done_tasks=done, error_tasks=errors,
            active_tasks=(1 if state == RUNNING else 0),
            detail={"job_name": job_name})

    # -------------------------------------------------------------- outputs --
    def fetch_outputs(self, job_id, output_glob, log=print):
        """Local Worker, local storage -- nothing to download."""
        import glob
        return sorted(glob.glob(output_glob))

    # ----------------------------------------------------------------- farm --
    def farm_status(self):
        ok, reason = self.available()
        return {"farm": self.name, "available": ok, "reason": reason,
                "log": config.BACKBURNER_SERVER_LOG}

    # ------------------------------------------------------------- internal --
    @staticmethod
    def _pgrep(pattern):
        return subprocess.run(["pgrep", "-f", pattern],
                              capture_output=True).returncode == 0

    @staticmethod
    def _read_log():
        try:
            with open(config.BACKBURNER_SERVER_LOG, errors="replace") as fh:
                return fh.readlines()
        except OSError:
            return []
