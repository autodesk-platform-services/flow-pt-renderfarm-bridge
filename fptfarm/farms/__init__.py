"""Farm backend registry."""

from .base import (Farm, JobStatus, Submission, TERMINAL_STATES,
                   PENDING, RUNNING, SUCCEEDED, FAILED, CANCELED)  # noqa: F401
from .backburner import BackburnerFarm
from .deadline_cloud import DeadlineCloudFarm
from .deadline_local import DeadlineLocalFarm
from .tractor import TractorFarm

_FARMS = {
    BackburnerFarm.name: BackburnerFarm,
    DeadlineCloudFarm.name: DeadlineCloudFarm,
    DeadlineLocalFarm.name: DeadlineLocalFarm,
    TractorFarm.name: TractorFarm,
}

FARM_NAMES = tuple(_FARMS)


def get_farm(name):
    """Instantiate a backend by name, e.g. 'deadline-local' or 'tractor'."""
    try:
        return _FARMS[name]()
    except KeyError:
        raise ValueError(
            f"unknown farm {name!r}; choose one of {', '.join(FARM_NAMES)}")


def list_farms():
    """Every farm with its availability on this machine.

    Deliberately tolerant: a machine will usually have only some of the farms
    reachable (Tractor is local-only; Deadline Cloud needs AWS auth), and
    listing must still work.
    """
    out = []
    for name in FARM_NAMES:
        try:
            farm = get_farm(name)
            ok, reason = farm.available()
            out.append({"farm": name, "available": ok, "reason": reason,
                        "bundles": list(farm.bundles)})
        except Exception as exc:
            out.append({"farm": name, "available": False,
                        "reason": f"{type(exc).__name__}: {exc}", "bundles": []})
    return out
