"""
The Flow PT side, shared by every farm backend.

Anything that reads from or writes to Flow PT lives here exactly once; a farm
backend only has to submit a job and report its state. Adding a farm must never
mean adding another copy of this.

Write-back targets the Task linked to a Version (its sg_task), falling back to
the Version when there is no linked Task.
"""

import datetime
import os
import subprocess

import shotgun_api3

from . import config

# Status codes differ per entity because each has its own status list:
#   Task     wtg / ip / fin / rrr
#   Version  na / rev / vwd / apr
# 'rrr' = "Render Ready for Review" is NOT a stock status -- create it in
# Admin -> Statuses and add it to the Task status field's valid values, or edit
# this map to match your site. Creating a Status via the API requires an `icon`.
STATUS_MAP = {
    "Task": {
        "submitted": "ip",     # In Progress -- the render is on the farm
        "success":   "rrr",    # Render Ready for Review
        "failure":   "ip",     # a stock Task status list has no error state
    },
    "Version": {
        "submitted": "rev",
        "success":   "apr",
        "failure":   "rev",
    },
}

# The Version's "RenderStatus" column: where a render job currently is. Flow PT
# derives the system name from the display name, so "RenderStatus" becomes
# `sg_renderstatus`.
RENDER_STATUS_FIELD = "sg_renderstatus"
RENDER_STATUS_VALUES = ("submitted", "in progress", "finished", "failed")

# Normalized farm job state -> RenderStatus. PENDING is left out on purpose: the
# value is already "submitted" from the moment the job was handed to the farm.
STATE_TO_RENDER_STATUS = {
    "RUNNING":   "in progress",
    "SUCCEEDED": "finished",
    "FAILED":    "failed",
    "CANCELED":  "failed",
}


# --------------------------------------------------------------------------- #
# Connection and lookup
# --------------------------------------------------------------------------- #
def connect():
    """Return an authenticated Flow PT handle.

    NB: shotgun_api3.Shotgun() is lazy -- it does not authenticate until the
    first real API call, so a 'connected' message here would be misleading.
    """
    config.load_env_file()
    missing = [k for k in ("FPT_SITE", "FPT_SCRIPT_NAME", "FPT_SCRIPT_KEY")
               if not os.environ.get(k)]
    if missing:
        raise RuntimeError(
            f"Missing Flow PT credentials: {', '.join(missing)}. Set them in the "
            f"environment or in {config.ENV_FILE} (see .fpt_env.example).")
    return shotgun_api3.Shotgun(os.environ["FPT_SITE"],
                                script_name=os.environ["FPT_SCRIPT_NAME"],
                                api_key=os.environ["FPT_SCRIPT_KEY"])


VERSION_FIELDS = ["code", "sg_path_to_frames", "sg_first_frame", "sg_last_frame",
                  "entity", "project", "sg_status_list", "sg_task"]


def get_version(sg, version_id):
    version = sg.find_one("Version", [["id", "is", version_id]], VERSION_FIELDS)
    if not version:
        raise RuntimeError(f"No Version found with id {version_id}.")
    return version


def get_task(sg, version):
    """Fetch the Task linked to a Version (its sg_task field), or None."""
    link = version.get("sg_task")
    if not link:
        return None
    return sg.find_one("Task", [["id", "is", link["id"]]],
                       ["content", "sg_status_list", "project", "entity"])


def writeback_target(sg, version, log=print):
    """The entity render results are written to: the linked Task if there is one.

    Notes, status, attachments and the thumbnail all go here. The review movie is
    the exception -- Task has no sg_uploaded_movie field, so it stays on the
    Version (see show_output).
    """
    task = get_task(sg, version)
    if task:
        log(f"  Write-back target: Task {task['id']} '{task.get('content')}'")
        return task
    log("  (Version has no linked Task; writing to the Version instead.)")
    return version


def frame_range(version, default=(1, 10)):
    """(first, last) from the Version, falling back to `default`."""
    first, last = version.get("sg_first_frame"), version.get("sg_last_frame")
    if first is None or last is None:
        return default
    return int(first), int(last)


# --------------------------------------------------------------------------- #
# Write-back
# --------------------------------------------------------------------------- #
def set_status(sg, entity, phase, log=print):
    """Set the status for a pipeline phase, mapped to this entity's status list.

    phase is 'submitted', 'success' or 'failure' -- not a raw status code, since
    a Task and a Version use different codes for the same pipeline state.
    """
    status = STATUS_MAP.get(entity["type"], STATUS_MAP["Version"])[phase]
    try:
        sg.update(entity["type"], entity["id"], {"sg_status_list": status})
        log(f"  {entity['type']} {entity['id']} status -> '{status}'")
    except Exception as exc:
        log(f"  (skipped status update to '{status}': {exc})")


def ensure_render_status_field(sg, log=print):
    """Create the Version 'RenderStatus' list column if the site doesn't have it.

    Needs schema-write permission, so run it once as an admin (`sample-project/cli.py
    init-fields`) -- the farm pipeline itself never creates fields. Safe to
    re-run: returns without changes if the field exists.
    """
    try:
        sg.schema_field_read("Version", RENDER_STATUS_FIELD)
        log(f"  Version.{RENDER_STATUS_FIELD} already exists.")
        return RENDER_STATUS_FIELD
    except Exception:
        pass    # not there (or unreadable) -- try to create it

    created = sg.schema_field_create(
        "Version", "list", "RenderStatus",
        {"valid_values": list(RENDER_STATUS_VALUES)})
    if created != RENDER_STATUS_FIELD:
        raise RuntimeError(
            f"Created field '{created}', but the code expects "
            f"'{RENDER_STATUS_FIELD}'. Update RENDER_STATUS_FIELD to match.")
    log(f"  Created Version.{created} with values "
        f"{', '.join(RENDER_STATUS_VALUES)}.")
    return created


def set_render_status(sg, version_id, value, log=print):
    """Set the Version's RenderStatus. Never raises: a missing column or a
    permission error must not break a render that is otherwise fine.
    Returns True if the value was written."""
    if value not in RENDER_STATUS_VALUES:
        raise ValueError(f"RenderStatus must be one of {RENDER_STATUS_VALUES}")
    try:
        sg.update("Version", version_id, {RENDER_STATUS_FIELD: value})
        log(f"  Version {version_id} RenderStatus -> '{value}'")
        return True
    except Exception as exc:
        log(f"  (skipped RenderStatus '{value}' on Version {version_id}: {exc})")
        return False


def add_note(sg, entity, subject, content, version=None, log=print):
    """Create a Note that shows on the Notes tab of the write-back target.

    Note.note_links does not accept a Task (its valid types are Asset, Shot,
    Version and so on); a Task goes in Note.tasks, which is what a Task page's
    Notes tab reads. So for a Task target the Note is set on `tasks`, and
    `note_links` gets the Version (or, with no Version given, the Task's own
    Asset/Shot) so it also appears on that page. A Version target is linked
    through `note_links` directly.
    """
    note = {"project": entity["project"], "subject": subject, "content": content}
    if entity["type"] == "Task":
        note["tasks"] = [{"type": "Task", "id": entity["id"]}]
        link = version or entity.get("entity")
    else:
        link = entity
    note["note_links"] = [{"type": link["type"], "id": link["id"]}] if link else []
    sg.create("Note", note)
    log(f"  Note added on {entity['type']} {entity['id']}: {subject}")


def attach_file(sg, entity, path, log=print):
    attach_id = sg.upload(entity["type"], entity["id"], path,
                          display_name=os.path.basename(path))
    log(f"  Attached '{os.path.basename(path)}' to {entity['type']} "
        f"{entity['id']} (Attachment id {attach_id}).")


def set_thumbnail(sg, entity_type, entity_id, path, log=print):
    try:
        sg.upload_thumbnail(entity_type, entity_id, path)
        log(f"  Thumbnail set on {entity_type} {entity_id} "
            f"from '{os.path.basename(path)}'.")
    except Exception as exc:
        log(f"  (couldn't set {entity_type} thumbnail: {exc})")


def make_review_movie(files, out_path, log=print):
    """Encode a frame sequence to mp4 for the Flow PT media viewer.

    Composites over white before flattening to yuv420p. Renders carry an alpha
    channel and the sky is often (0,0,0,0) -- transparent with black RGB -- so a
    straight conversion drops alpha and turns the background BLACK. Flow PT also
    regenerates the Version thumbnail from this movie, so the black would show
    up there too.
    """
    if len(files) < 2:
        return files[0] if files else None

    listing = out_path + ".txt"
    with open(listing, "w") as fh:
        for f in files:
            fh.write(f"file '{os.path.abspath(f)}'\nduration 0.0833\n")  # ~12 fps
        fh.write(f"file '{os.path.abspath(files[-1])}'\n")               # hold last
    cmd = [config.FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", listing,
           "-filter_complex",
           "color=c=white[bg];[bg][0:v]scale2ref[bg][v];"
           "[bg][v]overlay=shortest=1,pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p",
           "-r", "24", out_path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        log(f"  (ffmpeg '{config.FFMPEG}' not found; using a single frame)")
        return files[len(files) // 2]
    finally:
        if os.path.exists(listing):
            os.remove(listing)
    if r.returncode != 0:
        log("  (movie encode failed; using a single frame instead)")
        return files[len(files) // 2]
    return out_path


def upload_review_media(sg, version, path, log=print):
    try:
        sg.upload("Version", version["id"], path, field_name="sg_uploaded_movie",
                  display_name=os.path.basename(path))
        log(f"  Review media uploaded to Version (sg_uploaded_movie = "
            f"'{os.path.basename(path)}').")
    except Exception as exc:
        log(f"  (couldn't upload review media: {exc})")


def show_output(sg, version, target, files, log=print):
    """Make the render visible in Flow PT.

    Thumbnail goes on the write-back target (the Task, normally). The reviewable
    movie has to stay on the Version regardless: Task has no sg_uploaded_movie
    field, and the Flow PT player reads it from the Version.
    """
    if not files:
        return
    thumb = files[len(files) // 2]                 # representative middle frame
    set_thumbnail(sg, target["type"], target["id"], thumb, log=log)

    movie = make_review_movie(
        files, os.path.join(os.path.dirname(thumb), "review.mp4"), log=log)
    if movie:
        upload_review_media(sg, version, movie, log=log)


# --------------------------------------------------------------------------- #
# Finalize
# --------------------------------------------------------------------------- #
def fmt_duration(seconds):
    if seconds is None:
        return "n/a"
    if isinstance(seconds, datetime.timedelta):
        seconds = seconds.total_seconds()
    secs = int(round(seconds))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def finalize(sg, version, job, files, log=print):
    """Write a finished job's results back to Flow PT.

    job is a farms.base.JobStatus. files are the local output frames (already
    fetched by the backend). Returns True when the render succeeded.
    """
    target = writeback_target(sg, version, log=log)
    ok = job.state == "SUCCEEDED"
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    detail = [
        f"{job.farm} job {job.job_id} finished with status: {job.state}.",
        f"Completed at: {stamp}",
    ]
    if job.queue_wait is not None:
        detail.append(f"Queue wait:   {fmt_duration(job.queue_wait)}")
    if job.run_time is not None:
        detail.append(f"Render time:  {fmt_duration(job.run_time)}")
    if job.total_tasks:
        detail.append(f"Tasks:        {job.done_tasks}/{job.total_tasks} done, "
                      f"{job.error_tasks} errored")
    content = "\n".join(detail)

    add_note(sg, target, f"{job.farm} job {job.state}: {job.job_id}", content,
             version=version, log=log)

    if ok:
        for f in files:
            try:
                attach_file(sg, target, f, log=log)
            except Exception as exc:
                log(f"  (couldn't attach {os.path.basename(f)}: {exc})")
        show_output(sg, version, target, files, log=log)

    # Status last, so it only flips to "Render Ready for Review" once the frames
    # are actually attached and viewable.
    set_status(sg, target, "success" if ok else "failure", log=log)
    set_render_status(sg, version["id"], "finished" if ok else "failed", log=log)
    return ok
