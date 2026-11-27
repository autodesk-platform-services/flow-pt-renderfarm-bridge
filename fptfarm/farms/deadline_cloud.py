"""
AWS Deadline Cloud backend (the hosted service).

Not to be confused with on-premise Deadline (Deadline 10), which shares the
brand and nothing else: different CLI (deadlinecommand), different job format
(job/plugin info files rather than OpenJD bundles) and different auth. A
"deadline-local" backend for it is planned but not yet written.

Submits OpenJD job bundles through the `deadline` CLI and polls job state with
boto3. Renders run on service-managed fleets; output comes back as S3 job
attachments and has to be downloaded before Flow PT can attach it.
"""

import glob
import os
import re
import subprocess

from .. import config
from .base import (Farm, JobStatus, Submission,
                   PENDING, RUNNING, SUCCEEDED, FAILED, CANCELED)

# Deadline's taskRunStatus vocabulary -> ours.
_STATE_MAP = {
    "READY": PENDING, "STARTING": PENDING, "SCHEDULED": PENDING,
    "ASSIGNED": RUNNING, "RUNNING": RUNNING, "INTERRUPTING": RUNNING,
    "SUCCEEDED": SUCCEEDED,
    "FAILED": FAILED, "NOT_COMPATIBLE": FAILED,
    "CANCELED": CANCELED,
    "PENDING": PENDING, "SUSPENDED": PENDING,
}


class DeadlineCloudFarm(Farm):
    name = "deadline-cloud"
    bundles = ("file", "maya")

    # ---------------------------------------------------------------- setup --
    def available(self):
        if not os.path.isfile(config.DEADLINE_CLI):
            return False, f"deadline CLI not found at {config.DEADLINE_CLI}"
        try:
            from deadline.client import api  # noqa: F401
        except ImportError:
            return False, "the 'deadline' python package isn't importable"
        try:
            client, farm, queue = self._client()
        except Exception as exc:
            return False, f"couldn't build a Deadline client: {exc}"
        if not farm or not queue:
            return False, ("no default farm/queue configured -- run "
                           "'deadline config set defaults.farm_id ...'")
        try:
            client.get_queue(farmId=farm, queueId=queue)
        except Exception as exc:
            msg = str(exc)
            if "expired" in msg.lower() or "token" in msg.lower():
                return False, "AWS session expired -- run 'aws login'"
            return False, f"can't reach the queue: {msg[:120]}"
        return True, f"farm {farm}, queue {queue}"

    @staticmethod
    def _client():
        from deadline.client import api
        from deadline.client.config import get_setting
        return (api.get_boto3_client("deadline"),
                get_setting("defaults.farm_id"),
                get_setting("defaults.queue_id"))

    # --------------------------------------------------------------- submit --
    def submit(self, version, bundle="file", log=print, **params):
        if bundle not in self.bundles:
            raise ValueError(f"bundle must be one of {self.bundles}")

        name = version.get("code") or f"version-{version['id']}"
        vid = version["id"]
        first, last = version.get("sg_first_frame"), version.get("sg_last_frame")

        if bundle == "maya":
            start = first if first is not None else 1
            end = last if last is not None else 3
            out_dir = config.work_path(f"deadline_maya_{vid}")
            bundle_dir = os.path.join(config.BUNDLES_DIR, "maya_seq")
            scene = os.path.join(config.SCENES_DIR, "scene_maya.py")
            # CondaPackages is a queue-environment parameter: it tells the Conda
            # queue env to install Maya from the managed deadline-cloud channel.
            job_params = [f"SceneScript={scene}", f"OutDir={out_dir}",
                          f"Frames={start}-{end}", "CondaPackages=maya=2026"]
            output_glob = os.path.join(out_dir, "frame*.png")
            log(f"  Maya render: {name} frames {start}-{end} "
                f"({end - start + 1} tasks, Maya Software renderer)")

        else:  # "file" -- the hash stand-in, useful for testing the plumbing
            rng = (f"{first}-{last}" if first is not None and last is not None
                   else "n/a")
            fpt_path = version.get("sg_path_to_frames")
            fallback = os.path.join(config.DEADLINE_FILE_BUNDLE, "template.yaml")
            in_file = (fpt_path if fpt_path and os.path.isfile(fpt_path)
                       else fallback)
            bundle_dir = config.DEADLINE_FILE_BUNDLE
            job_params = [f"Message=Flow PT render: {name} (frames {rng})",
                          f"InFile={in_file}", "OutFile=hash.txt"]
            output_glob = config.work_path("hash.txt")
            log(f"  File/hash job: {name}")

        cmd = [config.DEADLINE_CLI, "bundle", "submit", bundle_dir]
        for p in job_params:
            cmd += ["-p", p]
        cmd.append("--yes")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"deadline submit failed:\n{r.stderr or r.stdout}")
        m = re.search(r"job-[0-9a-f]{32}", r.stdout + r.stderr)
        if not m:
            raise RuntimeError(f"submitted, but no job id in output:\n{r.stdout}")

        return Submission(farm=self.name, job_id=m.group(0),
                          output_glob=output_glob,
                          detail={"bundle": bundle})

    # --------------------------------------------------------------- status --
    def status(self, job_id):
        client, farm, queue = self._client()
        job = client.get_job(farmId=farm, queueId=queue, jobId=job_id)
        raw = job.get("taskRunStatus", "")
        created, started, ended = (job.get("createdAt"), job.get("startedAt"),
                                   job.get("endedAt"))
        counts = job.get("taskRunStatusCounts", {}) or {}
        return JobStatus(
            farm=self.name, job_id=job_id,
            state=_STATE_MAP.get(raw, PENDING), raw_state=raw,
            total_tasks=sum(counts.values()) if counts else 0,
            done_tasks=counts.get("SUCCEEDED", 0),
            error_tasks=counts.get("FAILED", 0),
            active_tasks=counts.get("RUNNING", 0) + counts.get("ASSIGNED", 0),
            queue_wait=((started - created).total_seconds()
                        if started and created else None),
            run_time=((ended - started).total_seconds()
                      if ended and started else None),
            detail={"lifecycle": job.get("lifecycleStatus", "")},
        )

    # -------------------------------------------------------------- outputs --
    def fetch_outputs(self, job_id, output_glob, log=print):
        """Job attachments live in S3 on a service-managed fleet and are not
        downloaded automatically. --ignore-storage-profiles avoids path-mapping
        prompts when submitting and downloading on the same machine."""
        cmd = [config.DEADLINE_CLI, "job", "download-output", "--job-id", job_id,
               "--conflict-resolution", "overwrite", "--ignore-storage-profiles",
               "--yes", "--output", "json"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            log(f"  (output download failed: {(r.stderr or r.stdout)[:200]})")
            return []
        return sorted(glob.glob(output_glob))

    # ----------------------------------------------------------------- farm --
    def farm_status(self):
        ok, reason = self.available()
        if not ok:
            return {"farm": self.name, "available": False, "reason": reason}
        client, farm, queue = self._client()
        fleets = client.list_fleets(farmId=farm).get("fleets", [])
        return {
            "farm": self.name, "available": True,
            "farm_id": farm, "queue_id": queue,
            "fleets": [{"name": f.get("displayName"), "status": f.get("status"),
                        "workers": f.get("workerCount")} for f in fleets],
        }
