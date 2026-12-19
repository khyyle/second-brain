"""Compilation outcomes retained on the run alongside counts and costs."""

from enum import Enum


class StageOutcome(Enum):
    """How a single stage ended; distinct from whether its worker is still running."""

    OK = "ok"
    PARTIAL = "partial"
    CAPPED = "capped"
    FAILED = "failed"
    STOPPED = "stopped"
