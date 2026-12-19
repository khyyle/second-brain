"""Cancellation, retry and recovery of build and grouping preview attempts."""

from collections.abc import Callable

import pytest
from django.test import Client

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services import build_runs
from second_brain.pipeline_config import PipelineConfig


def test_queued_cancellation_and_retry_create_distinct_attempts(
    api_client: Client, config: PipelineConfig
) -> None:
    source = config.raw_dir / "documents/a.md"
    source.parent.mkdir()
    source.write_text("original")
    snapshots = config.data_dir / ".backend/jobs"
    response = api_client.post(
        "/v1/builds", data={"dry_run": True}, content_type="application/json"
    )
    first_id = response.json()["id"]
    assert (snapshots / first_id / "raw/documents/a.md").read_text() == "original"
    assert api_client.post(f"/v1/jobs/{first_id}/cancel").json()["status"] == "cancelled"
    assert not (snapshots / first_id).exists()
    source.write_text("revised")
    assert build_runs.claim_next_run() is None
    retried = api_client.post(f"/v1/jobs/{first_id}/retry")
    assert retried.status_code == 202, retried.content
    assert retried.json()["id"] != first_id
    assert retried.json()["status"] == "queued"
    assert (snapshots / retried.json()["id"] / "raw/documents/a.md").read_text() == "revised"
    assert BuildRun.objects.get(pk=first_id).status == "cancelled"


@pytest.mark.usefixtures("config")
def test_recovery_interrupts_only_abandoned_running_jobs(
    job_factory: Callable[..., BuildRun],
) -> None:
    running = job_factory(kind="build", status="running")
    queued = job_factory(kind="preview")
    assert build_runs.recover_runs() == 1
    running.refresh_from_db()
    queued.refresh_from_db()
    assert (running.status, queued.status) == ("interrupted", "queued")
