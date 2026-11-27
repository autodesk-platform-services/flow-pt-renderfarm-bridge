"""
Paths, credentials and tunables shared by every farm backend.

Everything here is overridable by environment variable so the package works
from a git checkout or from a read-only install location.
"""

import os

# Package root = the repo root, one level above this file's package.
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(PACKAGE_DIR)

# Where renders, generated scenes and downloaded outputs go. Defaults to a
# sibling of the repo rather than inside it, so the checkout stays clean and may
# be read-only.
WORK_DIR = os.path.expanduser(
    os.environ.get("FPT_FARMS_WORK_DIR", "~/fpt-render-farms-work"))

BUNDLES_DIR = os.path.join(ROOT, "bundles")
SCENES_DIR = os.path.join(ROOT, "scenes")

# Registry of submitted-but-not-finalized jobs, across both farms.
REGISTRY = os.path.join(WORK_DIR, "pending_jobs.json")

# Credentials. Looked up in the environment first, then this file. Never commit
# it -- see .fpt_env.example. Keep it chmod 600.
ENV_FILE = os.path.expanduser(os.environ.get("FPT_ENV_FILE", "~/.fpt_env"))

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

# --- AWS Deadline Cloud ---------------------------------------------------- #
DEADLINE_CLI = os.path.expanduser(
    os.environ.get("DEADLINE_CLI", "~/venvs/deadline/bin/deadline"))
# The 'file' (hash stand-in) bundle from the deadline-cloud-samples repo. Only
# needed for bundle="file"; the maya bundle ships in bundles/.
DEADLINE_FILE_BUNDLE = os.path.expanduser(os.environ.get(
    "DEADLINE_FILE_BUNDLE", "~/deadline-cloud-samples/job_bundles/simple_file_job"))

# --- Pixar Tractor --------------------------------------------------------- #
TRACTOR_ROOT = os.environ.get("TRACTOR_ROOT", "/Applications/pixar/Tractor-2.4")
TRACTOR_ENGINE = os.environ.get("TRACTOR_ENGINE", "localhost:8080")
TRACTOR_SERVICE = os.environ.get("TRACTOR_SERVICE", "PixarRender")

# --- Maya (local, for tractor and deadline-local -- NOT the deadline-cloud
# Conda-based Maya, which is a separate managed install on AWS workers) ------ #
MAYA_BIN = os.environ.get(
    "MAYA_BIN", "/Applications/Autodesk/maya2026/Maya.app/Contents/bin")
MAYAPY = os.path.join(MAYA_BIN, "mayapy")
MAYA_RENDER = os.path.join(MAYA_BIN, "Render")

# --- RenderMan ------------------------------------------------------------- #
RMANTREE = os.environ.get("RMANTREE", "/Applications/pixar/RenderManProServer-27.2")

# --- Autodesk Backburner ---------------------------------------------------- #
BACKBURNER_ROOT = os.environ.get("BACKBURNER_ROOT", "/opt/Autodesk/backburner")
CMDJOB = os.environ.get("CMDJOB", os.path.join(BACKBURNER_ROOT, "cmdjob"))
# Backburner has no job-query CLI (unlike deadlinecommand's -GetJob); status is
# read back from the server's own text log, correlated by job name.
BACKBURNER_SERVER_LOG = os.environ.get(
    "BACKBURNER_SERVER_LOG",
    os.path.join(BACKBURNER_ROOT, "Network", "backburnerServer.log"))


def pixar_license():
    """<port>@<host> of the floating RenderMan license server, or "".

    Read lazily, not at import: it may come from the credentials file, which is
    loaded later. Spooled Tractor jobs pass this explicitly because blades do
    not inherit the submitting shell -- and prman with no license location
    aborts with R50009, while an unset RMANTREE fails misleadingly with
    'Could not load bxdf plugin "PxrDiffuse" in the path ".:."'.
    """
    load_env_file()
    return os.environ.get("PIXAR_LICENSE_FILE", "")


def load_env_file(path=None):
    """Populate FPT_* env vars from the credentials file if not already set."""
    path = path or ENV_FILE
    if not os.path.isfile(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def work_path(*parts):
    """Path inside WORK_DIR, creating the directory as needed."""
    p = os.path.join(WORK_DIR, *parts)
    os.makedirs(os.path.dirname(p) if os.path.splitext(p)[1] else p, exist_ok=True)
    return p
