"""
Registry of submitted-but-not-yet-finalized jobs, shared across both farms.

Each entry records which farm a job belongs to, so finalize can pick the right
backend without being told.
"""

import json
import os

from . import config


def load():
    if not os.path.isfile(config.REGISTRY):
        return []
    try:
        with open(config.REGISTRY) as fh:
            return json.load(fh)
    except (ValueError, OSError):
        return []


def save(entries):
    os.makedirs(os.path.dirname(config.REGISTRY), exist_ok=True)
    with open(config.REGISTRY, "w") as fh:
        json.dump(entries, fh, indent=2)


def add(farm, job_id, version_id, output_glob, writeback=True):
    entries = load()
    if not any(e["job_id"] == job_id and e["farm"] == farm for e in entries):
        entries.append({"farm": farm, "job_id": job_id,
                        "version_id": version_id, "output_glob": output_glob,
                        "writeback": writeback})
        save(entries)


def remove(job_id):
    save([e for e in load() if e["job_id"] != job_id])


def find(job_id):
    return next((e for e in load() if e["job_id"] == job_id), None)
