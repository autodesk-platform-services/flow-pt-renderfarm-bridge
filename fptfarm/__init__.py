"""
Flow PT + render farms.

Render a Flow PT Version on AWS Deadline Cloud or Pixar Tractor and publish the
result back onto the linked Task.

    from fptfarm import pipeline
    pipeline.submit(1234, "tractor")
    pipeline.finalize(1234, "12")
"""

__version__ = "0.1.0"

from . import config, fpt, pipeline, registry  # noqa: F401
from .farms import FARM_NAMES, get_farm, list_farms  # noqa: F401
