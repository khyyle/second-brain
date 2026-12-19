"""Durable FIFO queue for builds and grouping previews."""

from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.build_snapshots import (
    discard_snapshot,
    prune_snapshots,
)
from second_brain.django_config.errors import ConflictError, NotFoundError, ServiceError


def get_run(run_id: UUID) -> BuildRun:
    """Return an attempt or raise NotFoundError if its ID is unknown."""
    try:
        return BuildRun.objects.get(pk=run_id)
    except BuildRun.DoesNotExist as exc:
        raise NotFoundError("This job does not exist.") from exc


def list_runs(*, status: str | None, limit: int, offset: int) -> dict:
    """Return a page of attempts, newest first, optionally filtered by status."""
    if status is not None and status not in BuildRun.Status.values:
        raise ServiceError("Unknown job status.")
    runs = BuildRun.objects.all()
    if status is not None:
        runs = runs.filter(status=status)
    return {
        "items": list(runs.order_by("-created_at", "-id")[offset : offset + limit]),
        "total": runs.count(),
        "limit": limit,
        "offset": offset,
    }


def uses_sources(raw_paths: set[str]) -> bool:
    """Return whether a queued or running build or preview uses any of these paths.

    The check does not reserve the paths against new requests.
    """
    active = BuildRun.objects.filter(status__in=BuildRun.ACTIVE_STATUSES)
    return any(
        raw_paths.intersection(payload.get("sources", []))
        for payload in active.values_list("payload", flat=True)
    )


def claim_next_run() -> BuildRun | None:
    """Atomically mark the oldest queued run as running and record its start time.

    Return the claimed run, or None if the queue is empty.
    """
    with transaction.atomic():
        run = (
            BuildRun.objects.filter(status=BuildRun.Status.QUEUED)
            .order_by("created_at", "id")
            .first()
        )
        if run is not None:
            run.status = BuildRun.Status.RUNNING
            run.started_at = timezone.now()
            run.save(update_fields=["status", "started_at"])
        return run


def cancel(run_id: UUID) -> BuildRun:
    """Cancel queued work or request a cooperative stop for a running attempt."""
    with transaction.atomic():
        run = get_run(run_id)
        if run.status == BuildRun.Status.QUEUED:
            cancelled = BuildRun.objects.filter(pk=run_id, status=BuildRun.Status.QUEUED).update(
                status=BuildRun.Status.CANCELLED, cancel_requested=True, finished_at=timezone.now()
            )
            if cancelled:
                transaction.on_commit(lambda: discard_snapshot(run_id))
        elif run.status == BuildRun.Status.RUNNING:
            BuildRun.objects.filter(pk=run_id, status=BuildRun.Status.RUNNING).update(
                cancel_requested=True
            )
        return get_run(run_id)


def retry(run_id: UUID) -> BuildRun:
    """Create a fresh snapshot from current inputs and settings; keep the old attempt."""
    from second_brain.apps.compilation.services.build_requests import request_build

    old = get_run(run_id)
    if old.status not in {
        BuildRun.Status.FAILED,
        BuildRun.Status.CANCELLED,
        BuildRun.Status.INTERRUPTED,
    }:
        raise ConflictError("Only failed, cancelled, or interrupted jobs can be retried.")
    return request_build(
        full=old.payload.get("full", False),
        dry_run=old.payload.get("dry_run", False),
        preview=old.kind == "preview",
    )


def interrupt_queued_builds() -> int:
    """Mark all queued builds except dry runs as interrupted and return the count.

    The query does not distinguish sessions. It leaves grouping previews alone.
    """
    return BuildRun.objects.filter(
        Q(payload__dry_run=False) | Q(payload__dry_run__isnull=True),
        kind="build",
        status=BuildRun.Status.QUEUED,
    ).update(
        status=BuildRun.Status.INTERRUPTED,
        finished_at=timezone.now(),
        error="The backend stopped before this build started. Press Build to try again.",
    )


def recover_runs() -> int:
    """Mark all running attempts as interrupted and schedule snapshot cleanup.

    Return the number interrupted. Recovery assumes no attempt is still
    executing. Queued attempts keep their inputs.
    """
    interrupted = BuildRun.objects.filter(status=BuildRun.Status.RUNNING).update(
        status=BuildRun.Status.INTERRUPTED,
        finished_at=timezone.now(),
        error=(
            "The worker stopped before this attempt finished. Review its progress before retrying."
        ),
    )
    transaction.on_commit(prune_snapshots)
    return interrupted
