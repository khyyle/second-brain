"""HTTP entry points for build planning and compilation."""

from uuid import UUID

from django.http import HttpRequest
from ninja import Query, Router, Status

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.schemas import (
    BuildAction,
    BuildRequest,
    GroupingOverrides,
    GroupingPlan,
    JobOut,
    JobPage,
    JobProgress,
)
from second_brain.apps.compilation.services import build_log, build_requests, build_runs
from second_brain.apps.compilation.services.clustering import preview
from second_brain.django_config.schemas import ErrorResponse

router = Router(tags=["Compilation"])


@router.post(
    "/builds",
    response={
        202: JobOut,
        400: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        500: ErrorResponse,
        503: ErrorResponse,
    },
)
def request_build(request: HttpRequest, payload: BuildRequest) -> Status[BuildRun]:
    """Capture eligible sources and preferences, then queue a manual build.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    payload: BuildRequest
        Full-build and dry-run options.

    Returns
    -------
    Status[BuildRun]
        HTTP 202 containing the queued job with captured build inputs.
    """
    return Status(202, build_requests.request_build(**payload.model_dump()))


@router.post(
    "/grouping-plan/preview",
    response={202: JobOut, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def preview_grouping(request: HttpRequest) -> Status[BuildRun]:
    """Queue an optional chat-grouping preview from the current eligible sources.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.

    Returns
    -------
    Status[BuildRun]
        HTTP 202 containing the queued grouping-preview job.
    """
    return Status(202, build_requests.request_build(preview=True))


@router.get(
    "/grouping-plan",
    response={
        200: GroupingPlan | None,
        400: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
    },
)
def get_grouping(request: HttpRequest) -> dict | None:
    """Read the saved grouping preview and its user overrides.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.

    Returns
    -------
    dict | None
        Saved preview and overrides, or None if no preview exists.
    """
    return preview.get_grouping()


@router.put(
    "/grouping-plan/overrides",
    response={200: GroupingOverrides, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def update_grouping(request: HttpRequest, payload: GroupingOverrides) -> dict:
    """Validate and save exclusions and split groups for the current preview.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    payload: GroupingOverrides
        Excluded source paths and groups to split in the current preview.

    Returns
    -------
    dict
        Validated, persisted overrides.
    """
    return preview.update_grouping(payload.model_dump())


@router.delete(
    "/grouping-plan",
    response={204: None, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def clear_grouping(request: HttpRequest) -> Status[None]:
    """Discard the saved preview and overrides without changing source eligibility.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.

    Returns
    -------
    Status[None]
        HTTP 204 with no body after removing the preview and overrides.
    """
    preview.clear_grouping()
    return Status(204, None)


@router.get("/builds/actions", response=list[BuildAction])
def list_build_actions(request: HttpRequest) -> list[dict]:
    """List recent committed page creations and updates.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.

    Returns
    -------
    list[dict]
        Recorded page creations and updates, newest first.
    """
    return build_log.list_build_actions()


@router.get(
    "/jobs",
    response={200: JobPage, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def list_jobs(
    request: HttpRequest,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    """List attempts newest first, optionally filtered by status.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    status: str | None
        Optional job-status filter.
    limit: int
        Maximum number of jobs, from 1 to 200.
    offset: int
        Number of matching jobs to skip.

    Returns
    -------
    dict
        Jobs ordered newest first, matching total, limit, and offset.
    """
    return build_runs.list_runs(status=status, limit=limit, offset=offset)


@router.get(
    "/jobs/{job_id}",
    response={200: JobProgress, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def get_job(request: HttpRequest, job_id: UUID) -> dict:
    """Read an attempt and its latest recorded progress.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    job_id: UUID
        Job UUID.

    Returns
    -------
    dict
        Stored job and its current progress.
    """
    job = build_runs.get_run(job_id)
    return {"job": job, "progress": job.progress}


@router.post(
    "/jobs/{job_id}/cancel",
    response={200: JobOut, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def cancel_job(request: HttpRequest, job_id: UUID) -> BuildRun:
    """Cancel queued work or request a cooperative stop for a running attempt.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    job_id: UUID
        Job UUID.

    Returns
    -------
    BuildRun
        Cancelled queued job, running job with cancellation requested, or unchanged terminal
        job.
    """
    return build_runs.cancel(job_id)


@router.post(
    "/jobs/{job_id}/retry",
    response={
        202: JobOut,
        400: ErrorResponse,
        404: ErrorResponse,
        409: ErrorResponse,
        500: ErrorResponse,
        503: ErrorResponse,
    },
)
def retry_job(request: HttpRequest, job_id: UUID) -> Status[BuildRun]:
    """Accept a fresh attempt, applying the same prerequisites as the original request.

    Parameters
    ----------
    request: HttpRequest
        Incoming authenticated HTTP request.
    job_id: UUID
        UUID of a failed, cancelled, or interrupted job.

    Returns
    -------
    Status[BuildRun]
        HTTP 202 containing a new queued attempt.
    """
    return Status(202, build_runs.retry(job_id))
