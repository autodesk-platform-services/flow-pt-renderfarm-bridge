"""
The interface every render farm backend implements.

The point of this file is the *normalized* job state. AWS Deadline Cloud reports
a single taskRunStatus string; Tractor has no job state field at all and it must
be derived from per-task counts. Callers should never
have to know which farm they're talking to, so both are mapped onto one small
vocabulary here.
"""

from dataclasses import dataclass, field
from typing import Optional

# The only job states the rest of the codebase knows about.
PENDING = "PENDING"        # accepted, nothing running yet (queued/blocked)
RUNNING = "RUNNING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELED = "CANCELED"

TERMINAL_STATES = {SUCCEEDED, FAILED, CANCELED}


@dataclass
class JobStatus:
    """A farm-agnostic snapshot of one job."""
    farm: str
    job_id: str
    state: str                              # one of the constants above
    raw_state: str = ""                     # farm's own wording, for logs
    total_tasks: int = 0
    done_tasks: int = 0
    error_tasks: int = 0
    active_tasks: int = 0
    queue_wait: Optional[float] = None      # seconds
    run_time: Optional[float] = None        # seconds
    detail: dict = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def as_dict(self) -> dict:
        d = {
            "farm": self.farm,
            "job_id": self.job_id,
            "state": self.state,
            "raw_state": self.raw_state,
            "terminal": self.terminal,
            "tasks": {"total": self.total_tasks, "done": self.done_tasks,
                      "error": self.error_tasks, "active": self.active_tasks},
        }
        if self.queue_wait is not None:
            d["queue_wait_secs"] = round(self.queue_wait, 1)
        if self.run_time is not None:
            d["run_time_secs"] = round(self.run_time, 1)
        d.update(self.detail)
        return d


@dataclass
class Submission:
    """What a backend returns from submit()."""
    farm: str
    job_id: str
    output_glob: str
    detail: dict = field(default_factory=dict)


class Farm:
    """Base class for a render farm backend.

    A backend is responsible for submitting work and reporting its state. It
    never touches Flow PT -- that is fptfarm.fpt's job.
    """

    name = "farm"
    #: Human-readable renderers/bundles this farm can run.
    bundles: tuple = ()

    def available(self):
        """(bool, reason). Whether this farm can be used from this machine.

        Backends must not raise here -- the whole point is to let a caller list
        farms on a machine where one of them isn't installed or authenticated.
        """
        raise NotImplementedError

    def submit(self, version, bundle=None, **params) -> Submission:
        raise NotImplementedError

    def status(self, job_id) -> JobStatus:
        raise NotImplementedError

    def fetch_outputs(self, job_id, output_glob) -> list:
        """Make the rendered frames available locally and return their paths.

        A local farm has nothing to do; a cloud farm downloads job attachments.
        """
        raise NotImplementedError

    def farm_status(self) -> dict:
        """Health/capacity of the farm itself, for troubleshooting."""
        raise NotImplementedError
