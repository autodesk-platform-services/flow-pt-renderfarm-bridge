# Flow Production Tracking + Render Farms Pipeline

This sample shows how to connect Flow Production Tracking (Flow PT) to your
render farms, so a render can be started from a Flow PT **Version** and its
results show up in Flow PT without anyone copying files or updating statuses by
hand.

It helps you:

- **Submit a render** for a Version to **AWS Deadline Cloud**, **on-premise
  Deadline**, **Pixar Tractor** or **Autodesk Backburner**, from a command line
  or by ticking a checkbox on the Version in the Flow PT web UI.
- **Follow the job** to the end, whichever farm runs it, and see where it is in
  a **RenderStatus** column on the Version: `submitted`, `in progress`,
  `finished` or `failed`.
- **Publish the results back** onto the linked **Task**: a Note, the rendered
  frames, a thumbnail and a status update, plus a review movie on the Version.
- **Add another farm** by implementing a small interface, while reusing all of
  the Flow PT code.

```
Flow PT Version ──► pipeline.submit(version, farm)
                   │
     ┌─────────────┼──────────────┬──────────────┐
     ▼             ▼              ▼              ▼
Deadline Cloud  Deadline 10    Tractor        Backburner
(maya)          (prman/maya)   (prman/maya)   (maya)
OpenJD bundles  deadlinecommand .alf jobs     cmdjob
     └─────────────┼──────────────┴──────────────┘
                   ▼  normalized job state
        pipeline.finalize ──► Flow PT Task: Note + frames + thumbnail
                                           + status "Render Ready for Review"
                              Flow PT Version: review.mp4
                                              RenderStatus column
```

## Design

**The Flow PT side exists once**, in `fptfarm/fpt.py`. A farm backend only has to
submit a job and report its state; Task resolution, notes, attachments,
thumbnails, the review movie and status mapping are shared. Adding a farm means
implementing five methods, not another copy of the write-back layer.

**Job state is normalized.** Deadline Cloud reports a single `taskRunStatus`
string; Tractor has no job state field at all and it must be derived from
per-task counts. Both map onto `PENDING / RUNNING / SUCCEEDED / FAILED /
CANCELED`, so callers never branch on which farm they're using.

**Farms are independently optional.** Each backend answers `available()` with a
reason, and an unavailable farm never blocks the others, which matters because
Tractor is local-only and Deadline Cloud needs a live AWS session.

### Farms

| Farm | What | Renderers |
|---|---|---|
| `deadline-cloud` | AWS Deadline Cloud, the hosted service | `maya`, `file` |
| `tractor` | Pixar Tractor, local engine + blades | `prman`, `maya` |
| `deadline-local` | Deadline 10 on-premise, local Repository + Workers | `prman`, `maya`, `commandline` |
| `backburner` | Autodesk Backburner, local manager + server | `maya` |

Deadline Cloud and on-premise Deadline share a brand and nothing else: a
different CLI (`deadline` vs `deadlinecommand`), a different job format (OpenJD
bundles vs job/plugin info files) and different auth. They are therefore two
backends with explicit names rather than one ambiguous `deadline`.

## Layout

| Path | What |
|---|---|
| `fptfarm/fpt.py` | The Flow PT side, shared by every farm |
| `fptfarm/pipeline.py` | submit / watch / finalize, what every front end calls |
| `fptfarm/farms/base.py` | Farm interface + normalized `JobStatus` |
| `fptfarm/farms/deadline_cloud.py` | AWS Deadline Cloud backend (hosted) |
| `fptfarm/farms/deadline_local.py` | On-premise Deadline 10 backend |
| `fptfarm/farms/tractor.py` | Pixar Tractor backend |
| `fptfarm/farms/backburner.py` | Autodesk Backburner backend |
| [`sample-project/`](sample-project/README.md) | Command line tool and render poller |
| `bundles/`, `scenes/` | OpenJD job bundles and the sample scenes |
| `farmctl.sh` | Starts and stops the local farm daemons and the render poller |

## Setup

```bash
cp .fpt_env.example ~/.fpt_env && chmod 600 ~/.fpt_env    # then fill in
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
./sample-project/cli.py farms                             # what's usable here
```

Only the farms you actually use need to work. `farms` reports each one's
availability separately, and an unavailable farm never blocks the others.

**Deadline Cloud** needs the `deadline` CLI, a configured default farm/queue,
and a live AWS session. **Deadline local** needs a Deadline 10 Repository plus
`deadlinecommand`, and at least one Worker; run it under launchd, not from a
shell, so it keeps ownership of its render children. **Tractor** needs a local
engine and blade. Both prman farms need `RMANTREE` and `PIXAR_LICENSE_FILE`.
**Backburner** needs its manager and server daemons running (`cmdjob` at
`/opt/Autodesk/backburner/cmdjob`). Those are root LaunchDaemons installed by
the Backburner installer, not managed by this project.

Configuration is all environment variables; see `fptfarm/config.py`. Render
output goes to `FPT_FARMS_WORK_DIR` (default `~/fpt-render-farms-work`), outside
the repo.

### Tractor configuration

This repo doesn't include any of Pixar's Tractor configuration files. When
`./farmctl.sh start` brings up the Tractor engine, it copies the default config
from your own Tractor install (`$TRACTOR_ROOT/config`, by default
`/Applications/pixar/Tractor-2.4/config`) into the work directory and changes
two settings in the copy:

| File | Setting | Changed to |
|---|---|---|
| `tractor.config` | `TractorDataDirectory` | `<work dir>/tractor-data`, so the engine doesn't write to `/var/spool/tractor` |
| `blade.config` | `MaxSlots` | `4` (override with `BLADE_MAX_SLOTS`), so a blade renders four frames at once |

Your install's own files are never modified. If you'd rather set these by hand,
copy the defaults from your install and edit those two lines yourself, then
start the engine with `--configdir` pointing at your copy.
`./farmctl.sh render-config` writes the generated config without starting
anything, and stops with an error if your Tractor version words these settings
differently. After changing `BLADE_MAX_SLOTS`, restart the engine
(`./farmctl.sh restart`), not just the blade, because blades download their
config from the engine.

## Flow PT requirements

Render results are written to the Task linked to the Version (`sg_task`),
falling back to the Version when there isn't one.

The Task status list must contain the codes in `STATUS_MAP` (`fptfarm/fpt.py`).
`rrr` ("Render Ready for Review") is **not** a stock status: create it in
Admin → Statuses and add it to the Task status field's valid values, or edit
`STATUS_MAP` to suit your site. Creating a `Status` through the API requires an
`icon` entity link. A stock Task status list has no error state, so a failed
render leaves the Task `ip` rather than flagging it.

The review movie stays on the Version because Task has no `sg_uploaded_movie`
field and the Flow PT player reads it from the Version.

### RenderStatus column

Each Version carries a **RenderStatus** list column (`sg_renderstatus`) that
tracks the job and only ever shows one of four values: `submitted`,
`in progress`, `finished` or `failed`.

It is set to `submitted` as soon as the farm accepts the job and stays that way
while the job is queued. It changes to `in progress` while the job runs, and to
`finished` or `failed` when it ends. The value follows the job whenever its
status is read (`submit --watch` or the poller), and is set again at finalize.
A farm that rejects the submission, or a canceled job, ends as `failed`.

Updates are skipped when write-back is turned off, and a failed update is
logged but never fails the render.

![A Task's Versions tab in Flow PT, with the Render Farm, Submit Render and RenderStatus columns on each Version and the RenderStatus dropdown open, listing submitted, in progress, finished and failed](docs/images/versions-render-status.png)

*A Task's Versions tab: **Render Farm** and **Submit Render** are the fields that
queue a job from the web UI, and **RenderStatus** is a list column with four
values: `submitted`, `in progress`, `finished` and `failed`.*

Create the column once, with an account that has schema-write rights:

```bash
./sample-project/cli.py init-fields
```

Triggering renders from the Flow PT web UI is covered in the
[`sample-project/`](sample-project/README.md).

## Gotchas

Collected the hard way.

- **An unset `RMANTREE` looks exactly like a licence error**: prman reports
  `Could not load bxdf plugin "PxrDiffuse" in the path ".:."`. The `.:.` is the
  tell. Blades don't inherit your shell, so jobs pass it explicitly.
- **Tractor `-envkey` needs nested braces.** `{setenv A=1 B=2}` is split on
  whitespace into keys that match no handler, and the environment is silently
  dropped. Use `{{setenv A=1 B=2}}`, and never mix handler types on one command.
- **Tractor tasks stuck in `READY` with a healthy blade** means the engine has
  no licence. Look for `allowing [N] concurrent dispatched tasks` in its log.
- **`tq` isn't machine-readable**: ANSI colour, zeros printed as blanks, spaces
  inside timestamps. Parsed by column spans off the `==== ====` rule.
- **Renders are RGBA with transparent backgrounds**, which flatten to black in
  an mp4, so the review movie composites over white first.
- **A Deadline Worker whose task sticks in `Rendering` with no renderer process**
  had its child killed. Run the Worker under launchd, not from a shell. Its
  process is named `DeadlineWorker10`, so `pgrep -f deadlineworker` finds
  nothing even when it is running.
- **A local desktop Maya install holds ONE licence seat**, unlike prman's
  floating multi-seat licence. Spooling Maya frames in parallel launches
  several `maya -batch` processes that contend for that seat and hang at 0%
  CPU rather than erroring. Both local backends serialize the `maya` bundle
  (Tractor via `tractor-spool --maxactive=1`, Deadline via `ConcurrentTasks=1`,
  Backburner via `-serverCount:1`).
- **Flow PT script keys ending in `*`** include that character.
- **Backburner has no job-query CLI**, unlike `deadlinecommand -GetJob`. Status
  is read back from `backburnerServer.log`, correlated by job name. Frames that
  finish close together get reported as one `Block of 2 task(s) completed`
  line rather than two separate lines, so the count has to be summed from that
  line, not counted per-line.
- **`fpt_render_poller.py` doesn't hot-reload.** A running instance keeps
  executing the code it started with, so editing the file and leaving the old
  process running silently drops any behavior change. Symptom seen here: the
  checkbox cleared and a "Submitted" Note appeared, but the job was never
  finalized, because the running poller predated the change that added
  watch/finalize. `./farmctl.sh restart` after any edit.

## Status

Verified end to end on all local-render paths: `deadline-local` (prman and
Maya), `tractor` (prman and Maya) and `backburner` (Maya), each submitted
through the full Flow PT pipeline: rendered, attached to the linked Task with a
thumbnail, review movie on the Version, and the Task set to "Render Ready for
Review". `deadline-cloud` is implemented but untested here (AWS session kept
expiring).

`tractor` submits and writes back correctly; its renders need a Tractor-licensed
engine. `deadline-cloud` needs a live AWS session.

## License

See [LICENSE.md](LICENSE.md) for details.
