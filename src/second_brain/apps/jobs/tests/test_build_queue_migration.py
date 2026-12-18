"""Upgrading a vault retires only automatic attempts, including retry chains."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from second_brain.apps.jobs.models import Job
from second_brain.apps.jobs.services.job_queue import claim_next_job, recover_jobs


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("config")
def test_upgrade_keeps_build_history_and_queued_preview() -> None:
    before = [("jobs", "0002_job_heartbeat_at_job_progress")]
    history = Job.objects.create(kind="preview", status="succeeded")
    executor = MigrationExecutor(connection)
    targets = executor.loader.graph.leaf_nodes()
    executor.migrate(before)
    try:
        old_jobs = executor.loader.project_state(before).apps.get_model("jobs", "Job").objects
        assert old_jobs.get(pk=history.pk).lane == "build"
        first = old_jobs.create(lane="ingest", kind="ingest", status="interrupted")
        old_jobs.create(lane="ingest", kind="ingest", retry_of=first)
        old_jobs.create(lane="build", kind="index", status="running")
        build = old_jobs.create(
            lane="build", kind="build", status="running", progress={"current": 2}
        )
        preview = old_jobs.create(lane="build", kind="preview", payload={"sources": ["a.md"]})
    finally:
        MigrationExecutor(connection).migrate(targets)

    assert set(Job.objects.values_list("pk", flat=True)) == {history.pk, build.pk, preview.pk}
    assert recover_jobs() == 1
    interrupted = Job.objects.get(pk=build.pk)
    assert interrupted.status == "interrupted" and interrupted.progress == {"current": 2}
    claimed = claim_next_job()
    assert claimed.pk == preview.pk and claimed.payload == {"sources": ["a.md"]}
    assert claim_next_job() is None
