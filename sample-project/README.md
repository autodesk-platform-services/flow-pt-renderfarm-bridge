# Sample project

A working example of connecting Flow Production Tracking (Flow PT) to render
farms, built on the `fptfarm/` library. Starting from a Flow PT
**Version**, it submits a render job to a farm, follows the job until it ends,
and writes the results back to Flow PT. Read it as a reference for building
your own integration, or copy and adapt it.

When a job finishes, the linked **Task** receives a Note, the rendered frames,
a thumbnail and a status update. The **Version** receives a review movie, and
its **RenderStatus** column tracks the job along the way (`submitted`,
`in progress`, `finished` or `failed`).

## What it demonstrates

### Four render farms behind one interface

| Farm | What it is | Renderers |
|---|---|---|
| `deadline-cloud` | AWS Deadline Cloud, the hosted service | `maya`, `file` |
| `deadline-local` | Deadline 10 on-premise, local Repository and Workers | `prman`, `maya`, `commandline` |
| `tractor` | Pixar Tractor, local engine and blades | `prman`, `maya` |
| `backburner` | Autodesk Backburner, local manager and server | `maya` |

The farms differ in almost everything: the command line tool, the job format,
how jobs are authenticated and how progress is reported. The sample hides those
differences behind one small interface. A farm only has to submit a job and
report its state, and every farm's state is mapped onto the same five values:
`PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED` and `CANCELED`.

The Flow PT side is written once and shared by all four farms, so adding a
farm means implementing that interface, not another copy of the Flow PT code.
You choose the farm per job with `--farm` on the command line or, for the three
local farms, with the **Render Farm** field on a Version. A farm that isn't installed reports why and
never blocks the others.

### The Flow PT APIs it uses

All production tracking access goes through the Flow PT Python API
(`shotgun_api3`), authenticated with an API script. Everything that touches
Flow PT lives in one module, `fptfarm/fpt.py`.

| API call | Used for |
|---|---|
| `find`, `find_one` | Read the Version (frame range and linked Task) and the Task, and find Versions queued from the web UI |
| `update` | Set the Task or Version status and RenderStatus, and clear the **Submit Render** checkbox |
| `create` (Note) | Record the submission, the result and any failure on the Task |
| `upload` | Attach the rendered frames to the Task, and upload the review movie to the Version |
| `upload_thumbnail` | Set a representative frame as the Task thumbnail |
| `schema_field_create`, `schema_field_read` | Create the RenderStatus column once, with `init-fields` |

Results go to the Task linked to the Version (`sg_task`), and to the Version
itself when no Task is linked. The fields and statuses your site needs are
listed in the [root README](../README.md#flow-ptr-requirements).

## Files

| File | What it does |
|---|---|
| `cli.py` | Command line front end: list farms, submit a Version, watch it, finalize it |
| `fpt_render_poller.py` | Watches Flow PT for Versions queued from the web UI, then submits, watches and finalizes them |

Every script imports `fptfarm` from the repo root, so run them from anywhere.
Setup (credentials, Python environment, farm prerequisites) is in the
[root README](../README.md#setup).

## Command line

```bash
./cli.py farms                                             # what's usable here
./cli.py status --farm tractor                             # one farm's health
./cli.py submit --version 1234 --farm tractor --watch --finalize
./cli.py submit --version 1234 --farm deadline-cloud --bundle maya --watch --finalize
./cli.py submit --version 1234 --farm backburner --bundle maya --watch --finalize
./cli.py finalize --version 1234 --job 12                  # finalize a job submitted earlier
./cli.py pending                                           # jobs awaiting finalize
./cli.py init-fields                                       # create the RenderStatus column
```

`submit` takes a Flow PT Version id and a farm name. It reads the frame range
(`sg_first_frame`, `sg_last_frame`) from the Version, submits to the farm, and
with `--watch --finalize` follows the job to the end and writes the results to
the linked Task. `--no-writeback` skips all Flow PT writes.

`init-fields` creates the Version **RenderStatus** column once. It needs an
account with schema-write rights. The column is described in the
[root README](../README.md#renderstatus-column).

## Triggering from the Flow PT web UI

Flow PT's Action Menu Items (the right-click "run this" menu) are server-side
webhooks: Flow PT's own servers POST to a URL you register, so they only work
with a publicly reachable endpoint. The farms here are all local, with no public
endpoint, so this project polls instead. `fpt_render_poller.py` polls Flow PT
for two fields on a Version:
**Submit Render** (`sg_submit_render`, checkbox) and **Render Farm**
(`sg_render_farm`, dropdown: `tractor` / `backburner` / `deadline-local`). It
works the same way a Tractor blade or Deadline Worker polls for work. Setting
both from the web UI submits the job, watches it to completion and finalizes it,
with no separate `cli.py finalize` step:

```bash
./fpt_render_poller.py                  # polls every 120s
```

The checkbox clears as soon as the job is submitted, not when it finishes. Both
fields must exist on the Version entity in your Flow PT site.

The poller is managed by `farmctl.sh` in the repo root, alongside the Tractor
blade and Deadline Worker (`./farmctl.sh start|stop|restart|status|logs`). Like
them it runs under `launchctl submit`, not as a full LaunchAgent, so there is no
crash auto-restart and no reboot survival. It does not hot-reload: after editing
the script, run `./farmctl.sh restart`, or the old process keeps running old
code.
