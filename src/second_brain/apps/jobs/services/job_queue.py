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
from second_brain.apps.preferences.services.user_settings import get_preferences
from second_brain.django_config.errors import ConflictError, NotFoundError, ServiceError


def enqueue_job(
    kind: str, payload: dict, *, snapshot: dict | None = None, job_id: UUID | None = None
) -> BuildRun:
    """Persist a validated build request and its captured preferences.

    Parameters
    ----------
    kind: str
        Build or preview.
    payload: dict
        Validated operation arguments. Never contains credentials.
    snapshot: dict | None
        Captured preferences, or None to capture current preferences.
    job_id: UUID | None
        Preallocated identity when the input directory has already been prepared.

    Returns
    -------
    BuildRun
        Queued record visible to the worker only after its transaction commits.
    """
    if kind not in {"build", "preview"}:
        raise ServiceError("Unsupported job kind.")
    values = {
        "kind": kind,
        "payload": payload,
        "config_snapshot": snapshot
        if snapshot is not None
        else get_preferences().model_dump(mode="json"),
    }
    if job_id is not None:
        values["id"] = job_id
    return BuildRun.objects.create(**values)


def get_job(job_id: UUID) -> BuildRun:
    """Return an attempt or raise NotFoundError if its ID is unknown."""
    try:
        return BuildRun.objects.get(pk=job_id)
    except BuildRun.DoesNotExist as exc:
        raise NotFoundError("This job does not exist.") from exc


def list_jobs(*, status: str | None, limit: int, offset: int) -> dict:
    """Return a page of attempts, newest first, optionally filtered by status."""
    if status is not None and status not in BuildRun.Status.values:
        raise ServiceError("Unknown job status.")
    jobs = BuildRun.objects.all()
    if status is not None:
        jobs = jobs.filter(status=status)
    return {
        "items": list(jobs.order_by("-created_at", "-id")[offset : offset + limit]),
        "total": jobs.count(),
        "limit": limit,
        "offset": offset,
    }


def claim_next_job() -> BuildRun | None:
    """Claim the oldest queued attempt in one short IMMEDIATE SQLite transaction.

    The caller holds the exclusive build worker lock. Execution starts after commit.
    """
    with transaction.atomic():
        job = (
            BuildRun.objects.filter(status=BuildRun.Status.QUEUED)
            .order_by("created_at", "id")
            .first()
        )
        if job is not None:
            job.status = BuildRun.Status.RUNNING
            job.started_at = timezone.now()
            job.save(update_fields=["status", "started_at"])
        return job


def cancel(job_id: UUID) -> BuildRun:
    """Cancel queued work or request a cooperative stop for a running attempt."""
    with transaction.atomic():
        job = get_job(job_id)
        if job.status == BuildRun.Status.QUEUED:
            cancelled = BuildRun.objects.filter(pk=job_id, status=BuildRun.Status.QUEUED).update(
                status=BuildRun.Status.CANCELLED, cancel_requested=True, finished_at=timezone.now()
            )
            if cancelled:
                transaction.on_commit(lambda: discard_snapshot(job.pk))
        elif job.status == BuildRun.Status.RUNNING:
            BuildRun.objects.filter(pk=job_id, status=BuildRun.Status.RUNNING).update(
                cancel_requested=True
            )
        return get_job(job_id)


def retry(job_id: UUID) -> BuildRun:
    """Create a fresh snapshot from current inputs and settings; keep the old attempt."""
    from second_brain.apps.compilation.services.build_requests import request_build

    old = get_job(job_id)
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
    """Expire provider work from the previous app session before accepting new requests."""
    return BuildRun.objects.filter(
        Q(payload__dry_run=False) | Q(payload__dry_run__isnull=True),
        kind="build",
        status=BuildRun.Status.QUEUED,
    ).update(
        status=BuildRun.Status.INTERRUPTED,
        finished_at=timezone.now(),
        error="The backend stopped before this build started. Press Build to try again.",
    )


def recover_jobs() -> int:
    """Interrupt abandoned runs on worker respawn, not new requests from this session."""
    interrupted = BuildRun.objects.filter(status=BuildRun.Status.RUNNING).update(
        status=BuildRun.Status.INTERRUPTED,
        finished_at=timezone.now(),
        error=(
            "The worker stopped before this attempt finished. Review its progress before retrying."
        ),
    )
    transaction.on_commit(prune_snapshots)
    return interrupted
