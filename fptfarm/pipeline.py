"""
The orchestration layer: Flow PT on one side, a farm backend on the other.

This is where "render a Flow PT Version on farm X and publish the result back"
actually lives. Front ends (the CLI, the render poller) are thin wrappers over these
functions, so they can't drift apart.
"""

import time

from . import fpt, registry
from .farms import get_farm, TERMINAL_STATES


def submit(version_id, farm_name, bundle=None, writeback=True, log=print,
           sg=None, **params):
    """Render a Flow PT Version on the named farm. Returns a dict describing it."""
    farm = get_farm(farm_name)
    ok, reason = farm.available()
    if not ok:
        raise RuntimeError(f"farm '{farm_name}' is not usable here: {reason}")

    sg = sg or fpt.connect()
    version = fpt.get_version(sg, version_id)
    log(f"Version {version_id} '{version.get('code')}' -> {farm_name}")

    try:
        sub = farm.submit(version, bundle=bundle or farm.bundles[0], log=log,
                          **params)
    except Exception:
        if writeback:
            fpt.set_render_status(sg, version_id, "failed", log=log)
        raise
    registry.add(farm_name, sub.job_id, version_id, sub.output_glob,
                 writeback=writeback)

    target = None
    if writeback:
        # First, so the column is right even if a later write-back step fails.
        fpt.set_render_status(sg, version_id, "submitted", log=log)
        target = fpt.writeback_target(sg, version, log=log)
        fpt.add_note(
            sg, target, f"Submitted to {farm_name}: {sub.job_id}",
            f"{farm_name} job {sub.job_id} created from Version "
            f"{version.get('code')} (id {version_id}).\n"
            f"Bundle: {sub.detail.get('bundle')}\n"
            f"Output: {sub.output_glob}", version=version, log=log)
        fpt.set_status(sg, target, "submitted", log=log)

    return {
        "farm": farm_name,
        "job_id": sub.job_id,
        "version_id": version_id,
        "version_code": version.get("code"),
        "output_glob": sub.output_glob,
        "writeback_target": (f"{target['type']} {target['id']}" if target else None),
        **sub.detail,
    }


def status(job_id, farm_name=None):
    """Current state of a job. The farm is looked up from the registry if the
    caller doesn't know it."""
    entry = registry.find(job_id)
    if not farm_name:
        if not entry:
            raise RuntimeError(
                f"job {job_id} isn't in the registry -- pass farm= explicitly.")
        farm_name = entry["farm"]
    st = get_farm(farm_name).status(job_id)
    _sync_render_status(entry, st)
    return st


# job_id -> last RenderStatus written, so polling every few seconds only hits
# Flow PT when the state actually changes.
_synced = {}


def _sync_render_status(entry, st):
    """Mirror the job's state onto the Version's RenderStatus column.

    Best effort and silent: status() is a read, so a Flow PT problem here must
    never turn it into a failure.
    """
    if not entry or not entry.get("writeback", True):
        return
    value = fpt.STATE_TO_RENDER_STATUS.get(st.state)
    if not value or _synced.get(entry["job_id"]) == value:
        return
    try:
        if fpt.set_render_status(fpt.connect(), entry["version_id"], value,
                                 log=lambda *_: None):
            _synced[entry["job_id"]] = value    # a failed write is retried
    except Exception:
        pass


def watch(job_id, farm_name=None, timeout=3600, interval=10, log=print):
    """Poll until the job reaches a terminal state. Returns the final status."""
    deadline = time.monotonic() + timeout
    last = None
    while True:
        st = status(job_id, farm_name)
        line = (f"{st.state} ({st.raw_state}) "
                f"done={st.done_tasks}/{st.total_tasks} err={st.error_tasks}")
        if line != last:
            log(f"    {line}")
            last = line
        if st.terminal:
            return st
        if time.monotonic() >= deadline:
            log(f"  Timed out after {timeout}s; job still {st.state}.")
            return st
        time.sleep(interval)


def finalize(version_id, job_id, farm_name=None, log=print, sg=None):
    """Publish a finished job's results back to Flow PT."""
    entry = registry.find(job_id) or {}
    farm_name = farm_name or entry.get("farm")
    if not farm_name:
        raise RuntimeError(f"don't know which farm job {job_id} ran on; pass farm=.")
    output_glob = entry.get("output_glob")

    farm = get_farm(farm_name)
    st = farm.status(job_id)
    if st.state not in TERMINAL_STATES:
        return {"finalized": False, "reason": "job is not finished",
                **st.as_dict()}

    files = []
    if st.state == "SUCCEEDED" and output_glob:
        files = farm.fetch_outputs(job_id, output_glob, log=log)
        if not files:
            log(f"  (no output files matched {output_glob})")

    sg = sg or fpt.connect()
    version = fpt.get_version(sg, version_id)
    ok = fpt.finalize(sg, version, st, files, log=log)

    registry.remove(job_id)
    return {"finalized": True, "succeeded": ok, "frames": len(files),
            **st.as_dict()}
