"""Progress and cancellation for the compilation worker's current run."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import UUID

from second_brain.apps.compilation.models import BuildRun

_run_id: UUID | None = None
_shutdown = False


@dataclass(frozen=True)
class PipelineStatus:
    """A snapshot of pipeline progress stored on the active BuildRun row.

    Parameters
    ----------
    running: bool
        Whether progress is active. False retains the last counters and costs;
        it does not distinguish success, failure, and cancellation.
    phase: str
        Stage reporting progress, such as compilation or grouping.
    current: int
        Work items accounted for in this phase, excluding the item in progress.
    total: int
        Work items in the phase; zero for stages without per-item progress.
    updated_at: str
        UTC ISO 8601 timestamp of this progress snapshot.
    started_at: str
        ISO 8601 timestamp when this phase's run began.
    cost_usd: float | None
        Accumulated provider API cost in US dollars for this run, or None if unknown.
    current_sources: tuple[str, ...]
        Paths relative to raw/ for the sources currently being processed;
        empty when individual sources are not reported.
    current_started_at: str
        ISO 8601 start time of the current sources, or an empty string if unreported.
    current_cost_usd: float | None
        Provider API cost for the current sources, already included in cost_usd, or
        None if unknown.
    current_activity: str
        Short description of the current activity, or an empty string if unreported.
    """

    running: bool
    phase: str
    current: int
    total: int
    updated_at: str
    started_at: str
    cost_usd: float | None
    current_sources: tuple[str, ...]
    current_started_at: str
    current_cost_usd: float | None
    current_activity: str


def now_iso() -> str:
    """Read the current UTC time.

    Returns
    -------
    str
        Timezone-aware ISO 8601 timestamp.
    """
    return datetime.now(UTC).isoformat()


def update_progress(
    phase: str,
    current: int,
    total: int,
    started_at: str,
    current_sources: tuple[str, ...] = (),
    cost_usd: float | None = 0.0,
    current_started_at: str = "",
    current_cost_usd: float | None = 0.0,
    current_activity: str = "",
) -> None:
    """Replace progress on the bound run.

    Does nothing when no run is bound or the attempt is no longer running.

    Parameters
    ----------
    phase: str
        Current stage label, such as compile or grouping.
    current: int
        Items processed so far.
    total: int
        Total items in this run (0 when not a per-item stage).
    started_at: str
        ISO timestamp when this run began.
    current_sources: tuple[str, ...]
        Paths relative to raw/ for the sources currently being processed.
    cost_usd: float | None
        Accumulated API cost so far this run, or None if unknown.
    current_started_at: str
        ISO timestamp when processing of the current sources began.
    current_cost_usd: float | None
        API cost so far for the sources being compiled, or None if unknown.
    current_activity: str
        What the build agent is doing for them, as a short phrase.

    Returns
    -------
    None
    """
    status = PipelineStatus(
        running=True,
        phase=phase,
        current=current,
        total=total,
        updated_at=now_iso(),
        started_at=started_at,
        cost_usd=cost_usd,
        current_sources=current_sources,
        current_started_at=current_started_at,
        current_cost_usd=current_cost_usd,
        current_activity=current_activity,
    )
    if _run_id is not None:
        BuildRun.objects.filter(pk=_run_id, status=BuildRun.Status.RUNNING).update(
            progress=asdict(status)
        )


def finish_progress() -> None:
    """Mark the bound run's progress as inactive, retaining its counters and cost.

    Returns
    -------
    None
    """
    if _run_id is not None:
        run = BuildRun.objects.filter(pk=_run_id).first()
        if run is not None:
            progress = {**run.progress, "running": False}
            BuildRun.objects.filter(pk=_run_id).update(progress=progress)


def stop_requested() -> bool:
    """Check cooperative cancellation for this process's bound attempt.

    Returns
    -------
    bool
        True if process shutdown or cancellation of the bound run was requested.
    """
    return _shutdown or (
        _run_id is not None and BuildRun.objects.filter(pk=_run_id, cancel_requested=True).exists()
    )


def bind_run(run_id: UUID | None) -> None:
    """Set the active run identity for this worker process.

    Parameters
    ----------
    run_id: UUID | None
        Attempt to update, or None to clear the binding.

    Returns
    -------
    None
    """
    global _run_id
    _run_id = run_id


def request_shutdown() -> None:
    """Signal a cooperative stop without doing database I/O inside a signal handler.

    Returns
    -------
    None
    """
    global _shutdown
    _shutdown = True
