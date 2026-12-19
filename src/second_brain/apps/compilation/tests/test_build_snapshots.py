"""Only queued and running attempts need private copies of their inputs."""

import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import transaction

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services import build_runs
from second_brain.apps.compilation.services.build_requests import request_build
from second_brain.apps.compilation.worker import run_attempt
from second_brain.pipeline_config import PipelineConfig


def test_cancel_preserves_inputs_until_the_attempt_is_terminal(config: PipelineConfig) -> None:
    (config.raw_dir / "a.md").write_text("source")
    job = request_build(dry_run=True)
    copy = config.data_dir / ".backend/jobs" / str(job.pk) / "raw/a.md"
    with transaction.atomic():
        build_runs.cancel(job.pk)
        transaction.set_rollback(True)
    assert copy.read_text() == "source"

    running = build_runs.claim_next_run()
    assert running is not None
    build_runs.cancel(running.pk)
    assert copy.read_text() == "source"
    run_attempt(running)
    job.refresh_from_db()
    assert job.status == BuildRun.Status.CANCELLED
    assert not copy.exists()


@pytest.mark.usefixtures("connected_model")
def test_worker_recovery_reclaims_only_abandoned_inputs(config: PipelineConfig) -> None:
    (config.raw_dir / "a.md").write_text("source")
    jobs = config.data_dir / ".backend/jobs"
    abandoned = request_build(dry_run=True)
    assert build_runs.claim_next_run() == abandoned
    expired = request_build()
    preview = request_build(preview=True)
    orphan = jobs / str(uuid4()) / "raw"
    orphan.mkdir(parents=True)
    (orphan / "partial.md").write_text("killed before enqueue")
    unrelated = jobs / str(abandoned.pk) / "keep.txt"
    unrelated.write_text("unrelated")
    (jobs / "other").mkdir()
    (jobs / str(uuid4())).symlink_to(config.data_dir, target_is_directory=True)

    assert build_runs.interrupt_queued_builds() == 1
    assert build_runs.recover_runs() == 1
    abandoned.refresh_from_db()
    assert abandoned.status == BuildRun.Status.INTERRUPTED
    assert not (jobs / str(abandoned.pk) / "raw").exists()
    assert not (jobs / str(expired.pk)).exists()
    assert not orphan.exists()
    assert unrelated.read_text() == "unrelated"
    assert (jobs / "other").is_dir()
    assert (config.raw_dir / "a.md").read_text() == "source"
    assert (jobs / str(preview.pk) / "raw/a.md").read_text() == "source"
    run_attempt(build_runs.claim_next_run())
    preview.refresh_from_db()
    assert preview.status == BuildRun.Status.SUCCEEDED, preview.error
    assert not (jobs / str(preview.pk)).exists()


def test_cleanup_failure_keeps_outcome_and_retries_on_recovery(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = request_build(dry_run=True)
    snapshot = config.data_dir / ".backend/jobs" / str(job.pk)

    def busy(path: Path) -> None:
        raise PermissionError("snapshot busy")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", busy)
        run_attempt(build_runs.claim_next_run())
    job.refresh_from_db()
    assert job.status == BuildRun.Status.SUCCEEDED and snapshot.exists()
    assert build_runs.recover_runs() == 0
    assert not snapshot.exists()
