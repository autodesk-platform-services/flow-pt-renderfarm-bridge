"""
Pixar Tractor backend.

Drives the Tractor CLIs rather than its Python API: Tractor 2.4 ships a Python
*2* API (tractor.api.author / .query) which can't be imported alongside
shotgun_api3 in a modern Python 3 process.

    tractor-spool   submit an Alfred (.alf) job description to the engine
    tq              query job / task state back out of the engine

Renders are RenderMan (prman), one task per frame, on a local farm -- so output
is already on disk and needs no fetching.
"""

import glob
import math
import os
import re
import subprocess

from .. import config, mayascene
from .base import (Farm, JobStatus, Submission,
                   PENDING, RUNNING, SUCCEEDED, FAILED)


class TractorFarm(Farm):
    name = "tractor"
    bundles = ("prman", "maya")

    def __init__(self, engine=None):
        self.engine = engine or config.TRACTOR_ENGINE
        self.spool = os.path.join(config.TRACTOR_ROOT, "bin", "tractor-spool")
        self.tq = os.path.join(config.TRACTOR_ROOT, "bin", "tq")

    # ---------------------------------------------------------------- setup --
    def available(self):
        if not os.path.isfile(self.spool):
            return False, f"tractor-spool not found at {self.spool}"
        if not os.path.isdir(config.RMANTREE):
            return False, f"RMANTREE not found at {config.RMANTREE}"
        try:
            out = self._tq(["blades"])
        except Exception as exc:
            return False, f"engine {self.engine} not answering: {exc}"
        blades = [r for r in _parse_tq_table(out) if r.get("name")]
        if not blades:
            return False, (f"engine {self.engine} is up but no blades are "
                           f"registered -- start one with farmctl.sh")
        return True, f"engine {self.engine}, {len(blades)} blade(s)"

    # --------------------------------------------------------------- submit --
    def submit(self, version, bundle="prman", log=print,
               width=480, height=360, pixelvariance=0.05, threads=2, **params):
        if bundle not in self.bundles:
            raise ValueError(f"bundle must be one of {self.bundles}")

        vid = version["id"]
        name = version.get("code") or f"version-{vid}"
        first = version.get("sg_first_frame")
        last = version.get("sg_last_frame")
        frames = list(range(int(first), int(last) + 1)) if (first and last) \
            else list(range(1, 9))

        if bundle == "prman":
            import sys
            sys.path.insert(0, config.SCENES_DIR)
            import scene_prman

            out_dir = config.work_path(f"tractor_prman_{vid}")
            written = scene_prman.write_ribs(out_dir, frames, width, height,
                                             pixelvariance)
            log(f"  prman render: {name} frames {frames[0]}-{frames[-1]} "
                f"({len(frames)} tasks), {len(written)} RIB(s) -> {out_dir}")

            prman = os.path.join(config.RMANTREE, "bin", "prman")
            per_frame = {f: [prman, f"-t:{threads}", "-progress", rib]
                        for f, rib, _ in written}
            setenv = [f"RMANTREE={config.RMANTREE}"]
            license_server = config.pixar_license()
            if license_server:
                setenv.append(f"PIXAR_LICENSE_FILE={license_server}")
            output_glob = os.path.join(out_dir, "frame.*.png")

        else:  # "maya"
            out_dir = config.work_path(f"tractor_maya_{vid}")
            scene = mayascene.build(os.path.join(out_dir, "scene.ma"),
                                    shape=params.get("shape", "sphere"), log=log)
            log(f"  Maya render: {name} frames {frames[0]}-{frames[-1]} "
                f"({len(frames)} tasks)")

            # -s/-e take the SAME frame twice: one Render invocation per frame.
            per_frame = {f: [config.MAYA_RENDER, "-r", "sw", "-s", str(f),
                             "-e", str(f), "-rd", out_dir, scene]
                        for f in frames}
            setenv = []  # the Autodesk Licensing daemon is a local system
                         # service, not an env-var-based license file -- no
                         # PIXAR_LICENSE_FILE-style plumbing is needed here.
            output_glob = os.path.join(out_dir, "frame.*.png")
            # A desktop Maya install holds ONE seat, unlike prman's floating
            # multi-seat licence. Spooling all frames in parallel launches
            # several 'maya -batch' processes at once, which contend for that
            # single seat and hang at 0% CPU rather than erroring -- so this
            # bundle must run its tasks one at a time.
            params.setdefault("maxactive", 1)

        title = f"Flow PT v{vid} {name} {bundle} {frames[0]}-{frames[-1]}"
        alf = self._build_alf(title, per_frame, setenv=setenv,
                              comment=f"Flow PT Version {vid}",
                              metadata=f"fpt_version={vid}")
        alf_path = os.path.join(out_dir, "job.alf")
        with open(alf_path, "w") as fh:
            fh.write(alf)

        jid = self._spool(alf_path, maxactive=params.get("maxactive"))
        log(f"  Spooled to Tractor engine {self.engine} as jid {jid}")
        return Submission(farm=self.name, job_id=str(jid),
                          output_glob=output_glob,
                          detail={"bundle": bundle, "engine": self.engine})

    def _build_alf(self, title, per_frame_argv, setenv=None, comment="", metadata=""):
        """Alfred job text: one task per frame, each running its own argv,
        all runnable in parallel."""
        head = [f"Job -title {{{title}}}", f"-service {{{config.TRACTOR_SERVICE}}}"]
        if comment:
            head.append(f"-comment {{{comment}}}")
        if metadata:
            head.append(f"-metadata {{{metadata}}}")
        if setenv:
            # One 'setenv' envkey carrying every variable, in NESTED braces.
            # Two traps here, both of which make a render fail to find its own
            # config/plugins because the variable never reaches it:
            #   1. -envkey takes a Tcl *list*. Single braces let the Alfred
            #      parser split on whitespace, so "setenv A=1 B=2" arrives as
            #      three keys, none matching "setenv *" -> default handler,
            #      no env set at all.
            #   2. Tractor selects ONE env handler per command, so don't mix
            #      an '{rmantree=...}' key with a '{setenv ...}' key.
            head.append("-envkey {{setenv %s}}" % " ".join(setenv))

        tasks = []
        for frame, argv in sorted(per_frame_argv.items()):
            quoted = " ".join("{%s}" % a for a in argv)
            tasks.append(
                f"    Task {{frame {frame:04d}}} -cmds {{\n"
                f"        RemoteCmd {{{quoted}}} -service {{{config.TRACTOR_SERVICE}}}\n"
                f"    }}")
        return ("##AlfredToDo 3.0\n"
                f"{' '.join(head)} -subtasks {{\n" + "\n".join(tasks) + "\n}\n")

    def _spool(self, alf_path, maxactive=None):
        cmd = [self.spool, f"--engine={self.engine}"]
        if maxactive:
            cmd.append(f"--maxactive={maxactive}")
        cmd.append(alf_path)
        r = subprocess.run(cmd, capture_output=True, text=True)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0:
            raise RuntimeError(f"tractor-spool failed ({r.returncode}): {out.strip()}")
        m = re.search(r"jid:\s*(\d+)", out)
        if not m:
            raise RuntimeError(f"couldn't parse a job id from tractor-spool: {out.strip()}")
        return int(m.group(1))

    # --------------------------------------------------------------- status --
    def status(self, job_id):
        cols = ("jid,numtasks,numdone,numerror,numactive,numready,numblocked,"
                "elapsedsecs")
        rows = _parse_tq_table(self._tq(["jobs", f"jid={job_id}", "-c", cols]))
        if not rows:
            raise RuntimeError(f"Tractor engine doesn't know job {job_id}.")
        r = rows[0]
        total, done = _int(r.get("numtasks")), _int(r.get("numdone"))
        error, active = _int(r.get("numerror")), _int(r.get("numactive"))
        ready, blocked = _int(r.get("numready")), _int(r.get("numblocked"))

        # Tractor has no job state field -- derive it from the task counts.
        if total and done == total:
            state, raw = SUCCEEDED, "DONE"
        elif error and (active + ready + blocked) == 0:
            state, raw = FAILED, "ERROR"      # nothing left that could still run
        elif active:
            state, raw = RUNNING, "RUNNING"
        else:
            state, raw = PENDING, "PENDING"

        return JobStatus(farm=self.name, job_id=str(job_id), state=state,
                         raw_state=raw, total_tasks=total, done_tasks=done,
                         error_tasks=error, active_tasks=active,
                         run_time=float(r.get("elapsedsecs") or 0.0) or None,
                         detail={"ready": ready, "blocked": blocked})

    def task_errors(self, job_id):
        try:
            rows = _parse_tq_table(
                self._tq(["tasks", f"jid={job_id} and error", "-c", "tid,title=0"]))
        except RuntimeError:
            return []
        return [r.get("title", "") for r in rows]

    # -------------------------------------------------------------- outputs --
    def fetch_outputs(self, job_id, output_glob, log=print):
        """Local farm -- the blade wrote straight to the output directory."""
        return sorted(glob.glob(output_glob))

    # ----------------------------------------------------------------- farm --
    def farm_status(self):
        ok, reason = self.available()
        if not ok:
            return {"farm": self.name, "available": False, "reason": reason,
                    "engine": self.engine}
        blades = _parse_tq_table(self._tq(["blades"]))
        return {"farm": self.name, "available": True, "engine": self.engine,
                "blades": [{"name": b.get("name"), "profile": b.get("profile"),
                            "load": b.get("load")} for b in blades]}

    # ------------------------------------------------------------- internal --
    def _tq(self, args):
        cmd = [self.tq, f"--engine={self.engine}", "--nocolor", "--raw"] + args
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"tq failed ({r.returncode}): "
                               f"{((r.stderr or r.stdout) or '').strip()[:200]}")
        return r.stdout


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _parse_tq_table(text):
    """Parse tq's fixed-width table into a list of dicts.

    tq has no delimiter option, prints zero-valued cells as blanks, and puts
    spaces inside timestamps -- so splitting on whitespace loses columns. The
    '==== ====' rule under the header gives exact column spans, so slice on it.
    """
    lines = [ln.rstrip("\n") for ln in text.splitlines()]
    rule_idx = next((i for i, ln in enumerate(lines)
                     if ln.strip() and set(ln.strip()) <= {"=", " "}), None)
    if rule_idx is None or rule_idx == 0:
        return []
    spans = [(m.start(), m.end()) for m in re.finditer(r"=+", lines[rule_idx])]
    names = [lines[rule_idx - 1][s:e].strip() for s, e in spans]

    rows = []
    for ln in lines[rule_idx + 1:]:
        if not ln.strip():
            continue
        row = {}
        for i, (s, e) in enumerate(spans):
            # Last column slices to end of line, in case content overruns.
            row[names[i]] = (ln[s:] if i == len(spans) - 1 else ln[s:e]).strip()
        rows.append(row)
    return rows
