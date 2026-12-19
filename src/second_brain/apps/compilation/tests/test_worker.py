"""Worker outcomes preserve expected explanations and hide unexpected exception details."""

import pytest

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.worker import run_attempt
from second_brain.apps.inference.errors import InferenceUnavailableError
from second_brain.errors import SecondBrainError


@pytest.mark.parametrize(
    "failure,reason",
    [
        (
            InferenceUnavailableError("Local inference is still loading."),
            "Local inference is still loading.",
        ),
        (
            SecondBrainError("The model provider is unavailable. Try again later."),
            "The model provider is unavailable. Try again later.",
        ),
        (
            RuntimeError("sensitive internal implementation details"),
            "The operation failed unexpectedly. Review backend logs before retrying.",
        ),
    ],
)
@pytest.mark.usefixtures("config")
def test_failure_is_persisted_and_logged(active_job, monkeypatch, caplog, failure, reason):
    def fail(_):
        raise failure

    monkeypatch.setattr("second_brain.apps.compilation.worker._execute_run", fail)
    run_attempt(active_job)
    active_job.refresh_from_db()
    assert active_job.status == "failed"
    assert active_job.error == reason
    assert active_job.finished_at is not None
    assert f"Job {active_job.pk} (build) failed: {reason}" in caplog.text
    assert any(record.exc_info for record in caplog.records) == (
        not isinstance(failure, SecondBrainError)
    )


@pytest.mark.usefixtures("config")
def test_worker_retains_counts_and_marks_failed_results(
    active_job: BuildRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "second_brain.apps.compilation.worker._execute_run",
        lambda _: {
            "outcome": "failed",
            "reason": "Provider unavailable",
            "counts": {"completed": 1},
        },
    )
    run_attempt(active_job)
    active_job.refresh_from_db()
    assert active_job.status == "failed"
    assert active_job.result["counts"]["completed"] == 1
    assert active_job.error == "Provider unavailable"
